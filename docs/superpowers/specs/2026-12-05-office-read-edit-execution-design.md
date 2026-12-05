# Office Read and Edit Worker Integration Design

| 项目项 | 内容 |
|---|---|
| 文档版本 | 1.0 |
| 日期 | 2026-12-05 |
| 负责人 | BE2、BE3、BE4 |
| 上游文档 | `Design.md` v1.1、`tasks.md` v1.0 |
| 覆盖范围 | DOCX、XLSX、PPTX、PDF 读取；DOCX、XLSX、PPTX 编辑 |
| 代码边界 | `backend/app/worker/`、`backend/app/documents/`、`backend/app/validation/`、`backend/app/infrastructure/db/` |

## 1. 目标与非目标

本设计把已有 Office 读取器和编辑器接入真实 Worker 执行链，使以下 Job 可以从规划、执行、验证到结果交付完整运行：

1. `document.read` 读取 DOCX、XLSX、PPTX、PDF。
2. `document.edit` 编辑 DOCX。
3. `document.edit` 转换 XLSX。
4. `document.edit` 编辑或重排 PPTX。

读取 Job 生成结构化快照、来源定位和回答，不产生下载产物。编辑 Job 必须生成、验证并发布一个新 Artifact。

非目标：

- 不接入 PDF 编辑、合并、重建或页面重排；PDF 只读，并支持扫描页视觉 OCR。
- 不接入 `template.generate`、`document.generate`、`document.convert`、`image.compose`。
- 不开放 PowerPoint 新增图片；已有图片只支持通过形状操作调整位置和尺寸。
- 不实现修复循环、硬超时和完整预算控制，这些继续由 T61 承担。
- 不改变 Plan Compiler 的现有工具名和 Job DAG 契约。

## 2. 关键决定

### 2.1 使用组合执行器和显式注册表

`WorkerRunner` 继续只依赖 `JobExecutor` 协议。生产环境改为注入 `CompositeJobExecutor`，由它按 `execution_spec["tool"]` 和输入格式选择 handler。

工具注册表在 `runtime.py` 启动时显式构建，不使用 import side effect，也不使用全局可变注册。至少注册：

```text
document.read -> txt/md/csv legacy read executor
document.read -> docx/xlsx/pptx/pdf OfficeReadHandler
document.edit -> word.edit
document.edit -> excel.transform
document.edit -> ppt.edit
```

特定工具名也注册为可查询条目：

```text
pdf.read
word.read
word.edit
word.format
excel.read
excel.transform
ppt.read
ppt.edit
ppt.layout
```

PDF 读取使用文本层解析；无文本层页面通过视觉模型 OCR 回填。PDF 编辑仍不注册。

### 2.2 编辑计划在执行时生成

Plan Compiler 当前只保存用户目标、硬约束和输出槽，不包含可执行的编辑操作。编辑 handler 必须先读取源快照，再调用：

```python
await gateway.generate_spec(context, WordEditPlan)
await gateway.generate_spec(context, ExcelTransformPlan)
await gateway.generate_spec(context, PowerPointEditPlan)
```

上下文包含：

- 用户目标。
- 输出标签和硬约束。
- 源文件格式。
- 文档快照元数据、块文本和受控 locator。

上下文不得包含绝对路径、staging 路径或 Artifact 的真实文件路径。

模型输出必须通过对应 Pydantic Plan 校验。无效计划返回 `MODEL_OUTPUT_INVALID`，不得尝试执行部分操作。

### 2.3 所有交付型输出先验证再发布

编辑输出先写入：

```text
data/tasks/{task_id}/work/{turn_id}/{job_id}/attempt-{n}/staged/
```

验证通过后移动到：

```text
data/tasks/{task_id}/artifacts/{artifact_id}.{format}
```

验证失败时不创建 published Artifact。警告级验证可以发布，但 Job 状态必须为 `warning`。

### 2.4 本批只发布单文件 Artifact

所有编辑 Job 只产生一个结果文件，绑定 `Job.result_artifact_id` 和 `Job.current_artifact_id`，不创建 `ResultGroup`。结果文件使用 `ArtifactKind.RESULT`。

### 2.5 Office 操作在线程中执行

读取器和编辑器是同步文件操作。`CompositeJobExecutor` 使用 `asyncio.to_thread` 执行这些工作，避免阻塞 Worker 心跳。模型调用保持异步。

## 3. 模块结构

新增以下模块：

```text
backend/app/worker/tool_registry.py
backend/app/worker/composite_executor.py
backend/app/worker/office_read.py
backend/app/worker/office_edit.py
backend/app/worker/artifact_publisher.py
```

职责：

| 模块 | 职责 |
|---|---|
| `tool_registry.py` | 不可变工具元数据、格式路由、统一参数错误 |
| `composite_executor.py` | Job 分派、工具调用审计、公共事务、事件 |
| `office_read.py` | Office 快照生成、摘要、来源定位和读取结果构造 |
| `office_edit.py` | 编辑计划生成、格式分派、不变量检查和输出构建 |
| `artifact_publisher.py` | 快照持久化、暂存目录、验证、文件移动、Artifact 和 Job 结果绑定 |

修改：

```text
backend/app/worker/runtime.py
backend/app/api/errors.py
```

`runtime.py` 负责构建模型网关、Office gate、registry、publisher 和组合执行器。`errors.py` 只增加确实需要区分的新错误码。

## 4. 工具执行契约

### 4.1 ToolContext

handler 接收不可变上下文：

```text
task_id, turn_id, job_id, attempt_id
tool_name, job_type, goal, output_label
input_paths: tuple[ResolvedInput, ...]
workspace_root
staged_dir
gateway
office_gate
execution_spec
```

`ResolvedInput` 包含：

```text
kind: upload | artifact
id
format
path
sha256
role
ordinal
```

输入解析必须校验：

1. 属于当前任务的 upload 或 published Artifact。
2. 文件存在。
3. 实际 SHA-256 等于 JobInput 冻结值。
4. 格式与读取器或编辑器要求一致。

编辑 Job 必须恰好有一个 source artifact 或 uploaded file。

### 4.2 ToolResult

handler 不直接修改 Job 状态。它返回：

```text
status: succeeded | warning | failed
summary
message
snapshot
output_path
output_format
warnings
error_code
error_message
evidence
```

读取结果返回 `snapshot` 和消息。编辑结果返回暂存区中的 `output_path`。

## 5. Office 读取

### 5.1 支持格式

| 格式 | 读取器 |
|---|---|
| DOCX | `read_word_snapshot` |
| XLSX | `read_excel_snapshot` |
| PPTX | `read_powerpoint_snapshot` |
| PDF | `read_pdf_snapshot` + `enrich_pdf_snapshot_with_ocr` |

PDF 无文本页通过视觉模型 OCR 回填；OCR 块保留页码、阅读顺序、置信度和
`ocr=true` 属性。

### 5.2 快照持久化

快照 JSON 写入：

```text
data/tasks/{task_id}/snapshots/{snapshot_id}.json
```

数据库写入一条 `DocumentSnapshot`：

- `uploaded_file_id` 或 `artifact_id` 恰好一个非空。
- `format` 为源格式。
- `content_hash` 使用快照中的 SHA-256。
- `snapshot_path` 使用 data 目录相对路径。
- `metadata_json` 保存快照元数据、outline 和 warnings。

每个 `DocumentBlock` 写入对应 `ContentChunk`，保持原 ordinal、block id、文本和 locator。

同一输入和内容哈希已经存在快照时复用原快照和内容块，不重复写入。读取 handler 只返回快照对象，数据库事务由组合执行器统一提交。

### 5.3 回答与定位

读取结果生成一条回答消息，不生成 Artifact。回答包含：

- 文件基本信息。
- 前若干个标题、段落、工作表或幻灯片摘要。
- 至少一个合法 locator。
- 读取警告。

定位格式：

```text
[report.docx paragraph:2]
[budget.xlsx Orders!A1]
[deck.pptx slide:1 shape:3]
```

定位器只能来自快照，不自行推测。

### 5.4 验证

读取 Job 写入 `ValidationResult`：

- 有快照和合法 locator 时为 passed。
- 空文档或读取器警告时为 warning。
- reader 抛错时为 failed。

读取验证的 `artifact_id` 为 null。

## 6. Office 编辑

### 6.1 通用流程

1. 解析唯一输入并校验哈希。
2. 读取输入快照。
3. 构建模型上下文并生成格式专用 Plan。
4. 检查不支持的操作和路径字段。
5. 在 staged 目录生成新文件。
6. 运行验证。
7. 发布 Artifact 并更新 Job。
8. 写入 `tool.started`、`tool.finished`、`validation.finished`、`artifact.ready`。

### 6.2 DOCX

允许以下 `WordEditOperation`：

- `replace_paragraph`
- `format_paragraph`
- `insert_paragraph`
- `delete_paragraph`
- `replace_cell`
- `insert_table_row`
- `delete_table_row`
- `set_margins`

`format_paragraph` 支持字体、字号、颜色、粗体、斜体、下划线、对齐、行距、
段前段后、首行/左右缩进和段前分页。调用 `edit_word_document`。Plan 的
`refresh_fields` 可由计划设置；为 true 时注入共享 `OfficeComGate`。

验证预期包含替换后的文本，并至少运行：

- `file_reopen`
- `docx_structure`

### 6.3 XLSX

允许以下 `ExcelOperation`：

- `clean_whitespace`
- `convert_column_type`
- `drop_duplicates`
- `fill_missing`
- `filter_rows`
- `sort_rows`
- `group_summary`
- `fill_formula`
- `add_bar_chart`
- `add_line_chart`
- `add_pie_chart`

调用 `transform_excel_document`。模型 Plan 中不得包含外部工作簿或文件路径。需要重算时注入共享 `OfficeComGate.recalculate_excel`。

验证预期使用 `expected_cells`，并至少运行：

- `file_reopen`
- `xlsx_structure`

### 6.4 PPTX

允许以下 `PowerPointEditOperation`：

- `replace_shape_text`
- `replace_table_cell`
- `format_shape`
- `move_shape`
- `align_shape`
- `distribute_shapes`
- `set_notes`
- `add_slide`
- `duplicate_slide`
- `delete_shape`
- `delete_slide`
- `reorder_slides`
- `set_theme_font`
- `set_theme_colors`

PPT 图片修改限定为通过 `move_shape` 调整已有图片位置；公开计划不包含
新增图片或文件路径字段。

调用 `edit_powerpoint_document`。验证至少运行：

- `file_reopen`
- `pptx_structure`

### 6.5 Plan 审计

完整 Plan JSON 和其 SHA-256 写入：

- `ToolInvocation.request_json`
- `Artifact.metadata_json`
- `ValidationResult.evidence_json`

不记录模型回复中的隐藏推理或未校验原始文本。

## 7. Artifact 发布

### 7.1 发布事务

发布顺序：

1. 验证 staged 文件。
2. 生成 Artifact UUID。
3. 将文件原子移动到 artifacts 目录。
4. 创建 published Artifact。
5. 更新 `Job.current_artifact_id` 和 `Job.result_artifact_id`。
6. 写入 `artifact.ready` 事件。
7. 提交数据库事务。

任一步骤失败时：

- 不留下 published Artifact。
- 删除本次创建的 artifacts 文件。
- 保留失败的工具调用和验证证据。
- 返回 `TOOL_FAILED` 或更具体错误。

发布必须幂等。再次处理同一 Job 和 attempt 时，如果已存在同一 `job_attempt_id` 的 published result Artifact，则复用该 Artifact 和已冻结哈希，不重复移动文件或创建记录。

### 7.2 Artifact 元数据

`metadata_json` 至少包含：

```text
file_name
source_input_ids
source_sha256
tool_name
tool_version
job_attempt_id
plan_sha256
output_label
```

文件名只保存 basename 并用于展示，下载和预览继续按 Artifact UUID 解析。Artifact 固定写入 `kind=result`、`state=published`、`published_at` 和实际文件大小。

## 8. 错误处理

新增错误码：

| 错误码 | 场景 |
|---|---|
| `TOOL_NOT_REGISTERED` | 工具名没有可用 handler |
| `TOOL_INPUT_INVALID` | 输入数量、格式、归属或哈希不合法 |
| `EDIT_OPERATION_UNSUPPORTED` | 模型 Plan 包含本批不支持的操作 |
| `ARTIFACT_PUBLISH_FAILED` | 文件移动或 Artifact 登记失败 |

继续复用：

- `MODEL_OUTPUT_INVALID`
- `VALIDATION_FAILED`
- `TOOL_FAILED`
- `TOOL_TIMEOUT`
- `JOB_INPUT_UNAVAILABLE`
- `PATH_FORBIDDEN`

所有错误返回稳定 code，不把绝对路径、模型原始输出或异常堆栈写入用户可见错误。

## 9. 测试设计

### 9.1 注册表

- `document.read` 对 DOCX、XLSX、PPTX、PDF 解析到 Office 读取 handler。
- `document.edit` 对三种格式解析到正确编辑器。
- 未知工具返回 `TOOL_NOT_REGISTERED`。
- PDF 读取按页解析文本层，并对无文本页进入 OCR 分支。

### 9.2 读取

- DOCX 读取写入快照、内容块、回答、locator 和 passed 验证。
- XLSX 读取覆盖单元格、工作表和图表 locator。
- PPTX 读取覆盖幻灯片、形状、备注和 warning。
- PDF OCR 覆盖页码、置信度、批次处理和失败警告。
- 空文档或 reader warning 产生 warning，不产生伪成功 Artifact。
- 冻结哈希不一致时不读取。

### 9.3 编辑

- DOCX 替换、插入、删除、颜色、缩进、表格行和页边距后输出可重新打开。
- XLSX 类型转换、公式填充、筛选、汇总和图表后 `expected_cells` 可验证。
- PPTX 表格单元格、复制幻灯片、分布、主题色和重排后输出可重新打开。
- Word/PPT 渲染后的视觉问题能够阻止发布或产生 warning。
- 模型 Plan Schema 无效时不生成输出。
- 公开 PPT 计划中的 `add_picture` 或任何 `image_path` 字段被 Schema 拒绝。
- 源文件哈希在编辑期间变化时输出被删除。

### 9.4 发布与失败

- 验证通过后 Artifact 为 published，Job 绑定 result artifact。
- 验证 warning 时 Artifact 可发布，Job outcome 为 warning。
- 验证 failed 时没有 Artifact。
- 发布阶段异常时 artifacts 目录不残留文件。
- 同一 attempt 重复发布不会创建第二个 Artifact。
- 同一输入重复读取不会创建第二个 `DocumentSnapshot`。
- 事件顺序稳定，且包含 `artifact.ready`。

### 9.5 回归

- 现有 TXT、MD、CSV 读取测试继续通过。
- 现有 scheduler 的桩执行器测试继续通过。
- `runtime.py` 构建的生产执行器包含全部本批 handler。

## 10. 完成标准

- `uv run pytest backend/tests` 通过。
- `uv run ruff check .` 通过。
- `uv run pyright backend app scripts` 零错误。
- Office 读取和编辑端到端集成测试通过。
- 生产 `runtime.py` 不再只注入 `ReadJobExecutor`。
- 编辑成功结果可从现有下载接口获取。
- 未验证输出不会发布。

## 11. 风险与边界

- 模型生成的编辑 locator 可能不存在，编辑器和验证器必须返回稳定失败，不自动猜测邻近对象。
- Excel 行移动操作遇到公式、图表或 defined name 时沿用现有安全拒绝。
- Word 字段刷新依赖 Windows Office COM；不可用时明确失败或保留 warning，不伪造刷新成功。
- PPTX 动画、SmartArt 和复杂对象只读取或保留，不做视觉保真承诺。
- Word/PPT 视觉验证依赖 Windows Office COM 和视觉模型；不可用时产生
  `OFFICE_VISUAL_VALIDATION_UNAVAILABLE` warning。
- PDF OCR 依赖视觉模型；失败时保留文本层结果并产生 `PDF_OCR_UNAVAILABLE`
  warning。
- 从零生成、模板生成和图像合成不在产品范围内，模型输出契约禁止产生这三种任务类型。
