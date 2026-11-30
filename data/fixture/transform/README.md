# transform/：转换夹具（T70 交付物）

> 对应任务：T70（DI1）补齐转换、模板和生成夹具。
> 本目录不存二进制样本，而是把 `samples/` 里的真实文档组合成一组**转换用例**，逐条对上 `backend/app/conversion/registry.py` 的注册表。

## 文件

| 文件 | 作用 |
| --- | --- |
| `transform-cases.csv` | 每条用例：源夹具、源格式、目标格式、期望保真度、校验方式、断言 |

## 字段

| 列 | 含义 |
| --- | --- |
| `case_id` | 用例标识，同时是测试参数化 id |
| `source_fixture` | 相对 `data/fixture/` 的源文件 |
| `source_format` / `target_format` | 支持的 7 种格式之一 |
| `expected_fidelity` | 必须与注册表一致：`lossless` / `lossy` / `visual` |
| `verification` | `offline`（CI 真实执行）或 `office_gate`（依赖 Office COM，CI 只校验注册表） |
| `expected_assertions` | `key=value;` 形式，成功用例断言产物，风险用例用 `error=CODE` |
| `notes` | 人读说明 |

## 断言键

| 键 | 含义 |
| --- | --- |
| `output_suffix` | 产物后缀 |
| `min_output_bytes` | 产物最小字节数 |
| `min_outputs` | 产物数量（PDF 转图会产出一组页面图） |
| `must_open` | 必须能被对应 reader 重新打开 |
| `min_text_length` | 文本类产物的最少字符数 |
| `min_paragraphs` | Word 段落数下限 |
| `inline_images` | Word 内嵌图片数量（精确值） |
| `min_rows` | 表格类产物的最少行数 |
| `min_pages` | PDF 页数下限 |
| `image_min_width` | 图片宽度下限 |
| `error` | 风险用例期望的稳定错误：`DOCX_READ_FAILED`、`FileDataError` |

## 覆盖

- 文本：txt、md、csv ↔ docx / pdf / md
- 办公：docx、pptx、xlsx → txt / md / csv
- PDF：pdf → txt / md / csv / png
- 图片：png → docx / pdf
- 门禁：docx / xlsx / pptx → pdf（需要 Office COM，CI 不执行）
- 风险：损坏 OOXML、损坏 PDF 必须被拒绝且不留下产物

## 用法

```powershell
uv run pytest backend/tests/test_fixture_workflow.py -k transform
```

## 注意

1. 转换产物不得覆盖源文件，也不得写到 workspace 之外；测试会把 `data/fixture` 复制到临时目录再跑。
2. GBK 文本与畸形 CSV 在转换层会走编码回退，不作为转换风险用例；它们的拒绝语义由 `samples/badcases/` + `expected/` 负责。
3. 大文件组合（例如 1034 行 CSV 转 Word 表格）耗时长，转换用例统一选用体积可控的 `v01` 小样本；真实大样本保留在 `csv-to-xlsx` 这类轻量路径上。
