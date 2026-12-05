# cases/：生成夹具（T70 交付物）

> 对应任务：T70（DI1）补齐转换、模板和生成夹具。
> 本目录存放**从零生成文档**的结构化规格（`GenerationSpec`），用于验证 `backend/app/scheduling/generation.py` 的契约校验与 `backend/app/generation` 的真实构建。

## 文件

| 文件 | 作用 |
| --- | --- |
| `generation-docx-v01.json` | Word：两个章节 + 要点 + 三线表 |
| `generation-xlsx-v01.json` | Excel：两个结构表落两个 Sheet |
| `generation-pptx-v01.json` | PPT：三页幻灯片，首页带数据表 |
| `generation-md-v01.json` | Markdown：二级标题 + 管道表 |
| `generation-txt-v01.json` | 纯文本：章节 + 空格对齐表 |
| `generation-csv-v01.json` | CSV：首张表落表头与记录 |
| `generation-pdf-v01.json` | PDF：**不能直接生成**，必须拆成“生成 DOCX + 转 PDF” |
| `generation-cases.csv` | 汇总清单：目标格式、是否可直接生成、章节/表/页数量 |

## 字段

| 列 | 含义 |
| --- | --- |
| `case_id` | 用例标识，同时是测试参数化 id |
| `spec_file` | 规格 JSON 文件名 |
| `target_format` | `docx` / `xlsx` / `pptx` / `md` / `txt` / `csv` / `pdf` |
| `buildable` | `true` 表示走 `DIRECT_GENERATION_FORMATS` 直接构建；`pdf` 为 `false` |
| `section_count` / `table_count` / `slide_count` | 规格内的结构数量，测试逐项核对 |

## 断言口径（测试自动推导，不写死在清单里）

- 规格必须通过 `parse_generation_spec`，标题、`verification_assertions` 非空。
- `spec_is_buildable` 必须与 `buildable` 列一致。
- 直接生成的用例会真实构建，并检查：章节标题出现在正文、Word 表格数、Excel Sheet 数、PPT 页数、CSV 表头与行数。
- `pdf` 用例必须抛 `GenerationBuildError`，且不留下 PDF 产物。

## 用法

```powershell
uv run pytest backend/tests/test_fixture_workflow.py -k generation
```

## 注意

1. 规格只描述内容，不写绝对路径；图片字段留空，避免把渲染路径写进断言。
2. `verification_assertions` 是给人读的验收口径，测试用结构推导做机器校验，两者不重复维护。
3. 新增格式或章节时同步 `generation-cases.csv` 的数量列，否则测试会在数量核对处失败。
