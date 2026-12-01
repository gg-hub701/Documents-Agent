# Agent 夹具规范卡（fixture spec）

> 适用范围：前端组、后端组、数据与联调组共用。
> 全部夹具为本地固化样例，**支持断网执行，不访问任何外部网络资源**。
> `v01` 保留原始基线；真实文档升级为 `v02`。每类格式另有一个风险样例，预期结果见 `expected/` 或 manifest 的 `expected_outcome`。

## 1. 目录结构

```
data/fixture/
├── samples/                  # 只读基准和风险样例
│   ├── *-minimal-v01.*       # 原始基线
│   ├── *-minimal-v02.*       # 当前真实文档
│   ├── md-minimal-v01.md
│   └── badcases/             # 每类格式的风险样例
├── expected/                 # 预期结果基准（T45 交付物）
│   ├── *.expected.json
│   ├── expected-manifest.csv
│   ├── locators.json
│   ├── _extract.ps1
│   ├── build-expected.ps1
│   ├── verify-expected.ps1
│   └── README-expected.md
├── cases/                    # 从零生成的结构化规格（GenerationSpec）
├── templates/                # 带标记的 OOXML 模板与渲染预期
├── transform/                # 真实转换用例与断言
├── hash-manifest.csv         # 固定哈希清单（SHA-256）
├── verify.ps1                # 手工校验脚本
└── docs/
    └── minimal-fixtures.md
```

目录约定：

- `samples/badcases/`：每类格式的损坏、乱码等风险夹具
- `templates/`：模板夹具，清单为 `template-manifest.csv`，渲染预期在 `expected/`
- `transform/`：转换夹具，清单为 `transform-cases.csv`，不重复存二进制
- `cases/`：生成夹具，规格为 `generation-*-v01.json`，清单为 `generation-cases.csv`

## 2. 命名规范（强制）

```
[类型]-[用途]-[版本].[后缀]
```

| 段 | 取值 |
| --- | --- |
| 类型 | `txt` / `csv` / `docx` / `xlsx` / `pptx` / `pdf` / `png` / `md` |
| 用途 | `minimal`（基准）、`long`（长文本）、`broken`（损坏）、`utf8bom` / `gbk`（编码测试） |
| 版本 | `v01`、`v02`…… 两位数字 |

合法：`txt-minimal-v01.txt`、`docx-broken-v01.docx`
禁止：中文名、空格、下划线、`测试文件.docx` 这类随意命名。

## 3. 只读规则

1. `samples/` 内的样例**任何人不得直接修改**。
2. 需要调整样例时：复制成新版本文件（`v01` → `v02`），旧件保留，`hash-manifest.csv` 新增一行。
3. 每次清单变更必须提交 Git，提交信息写清：升了哪个夹具、为什么升。
4. 联调 / 回归前**先跑 verify.ps1 和 verify-expected.ps1**，不通过就不测。
5. 仓库通过 `.gitattributes` 对 `samples/` 禁用换行转换，确保 Windows 和 Linux 检出的字节一致。

## 4. 清单字段说明（hash-manifest.csv）

| 列 | 含义 |
| --- | --- |
| `file_path` | 相对 `data/fixture/` 的路径，如 `samples/txt-minimal-v01.txt` |
| `file_name` | 文件名 |
| `sha256_hash` | 当前文件的 SHA-256（64 位小写十六进制） |
| `file_size` | 字节数 |
| `format` | 编码 / 容器格式 |
| `fixture_type` | 规范格式类型，取值与命名前缀一致 |
| `classification` | `normal` 或 `risk` |
| `expected_outcome` | normal 为 `PARSED`；risk 为稳定的拒绝码 |
| `source` | 来源：本地固化，不含网络下载依赖 |
| `scale` | 数据规模（多少行、几页、多大） |
| `version` | 版本号 |
| `target` | 该夹具的离线测试定位（测什么） |

## 5. 校验脚本用法

```powershell
# 夹具字节校验
powershell -NoProfile -File .\data\fixture\verify.ps1

# 预期结果校验
powershell -NoProfile -File .\data\fixture\expected\verify-expected.ps1

# 夹具变更后重新生成预期基准
powershell -NoProfile -File .\data\fixture\expected\build-expected.ps1
```

返回码：`0` 全部一致 / `1` 有不一致 / `2` 清单或基准缺失。
CI 会执行 Python 夹具测试，并使用真实文档 reader 校验定位器，同时在 Windows PowerShell 下运行两个校验脚本。

## 6. 各夹具的预期定位

| 夹具 | 实际内容 | 测什么 |
| --- | --- | --- |
| `txt-minimal-v02.txt` | 真实短文本，2859 B | 文件读取、文本分片、RAG 入库、前端预览 |
| `csv-minimal-v02.csv` | 1034 行×6 列，57924 B | 表格解析、字段抽取、结构化工具调用 |
| `docx-minimal-v02.docx` | 真实多段落文档（已去外链） | docx 解析、文本抽取、文档工具 |
| `xlsx-minimal-v02.xlsx` | 单 Sheet 工作簿，29380 B | 表格解析、单元格读取、导出校验基准 |
| `pptx-minimal-v02.pptx` | 2 页演示文稿，895489 B | PPT 文本抽取、文档解析 |
| `pdf-minimal-v02.pdf` | 单页真实版面，581407 B | PDF 文本提取、RAG 检索基准 |
| `png-minimal-v02.png` | 1280×853，2069007 B | 图片上传、前端预览、本地 OCR |
| `md-minimal-v01.md` | 标题、段落和表格 | Markdown 解析与安全渲染 |

### 风险样例

| 夹具 | 预期状态 |
| --- | --- |
| `badcases/txt-gbk-v01.txt` | `UNSUPPORTED_ENCODING` |
| `badcases/csv-broken-v01.csv` | `MALFORMED_CSV` |
| `badcases/docx-broken-v01.docx` | `INVALID_OOXML` |
| `badcases/xlsx-broken-v01.xlsx` | `INVALID_OOXML` |
| `badcases/pptx-broken-v01.pptx` | `INVALID_OOXML` |
| `badcases/pdf-broken-v01.pdf` | `INVALID_PDF` |
| `badcases/png-broken-v01.png` | `INVALID_PNG` |
| `badcases/md-gbk-v01.md` | `UNSUPPORTED_ENCODING` |

## 7. 新增夹具流程

1. 按命名规范新建文件，内容真实且规模可控（单文件建议 <5 MB）。
2. 在 `hash-manifest.csv` 追加一行，`sha256_hash` 用 `Get-FileHash -Algorithm SHA256` 实算，不要手填。
3. 在 `expected/locators.json` 增加格式定位器；risk 增加失败位置和 `expected_outcome`。
4. 跑 `build-expected.ps1` 生成该夹具的预期基准。
5. 跑 `verify.ps1`、`verify-expected.ps1`、`test_fixture_manifest.py`、`test_fixture_locators.py` 和 `test_fixture_workflow.py`，确认均通过。
6. 提交 Git，并在群里通知三组：新增了什么夹具、测什么。

## 8. 转换 / 模板 / 生成夹具的增量规则

| 目录 | 清单 | CI 校验 |
| --- | --- | --- |
| `templates/` | `template-manifest.csv` | 哈希、标记数量、无外链，渲染结果与 `expected/*.json` 逐字段一致 |
| `transform/` | `transform-cases.csv` | 格式组合必须已在 `default_conversion_registry()` 注册，`expected_fidelity` 与注册表一致，离线用例真实执行 |
| `cases/` | `generation-cases.csv` | 规格通过 `parse_generation_spec`，可直接生成的格式真实构建，PDF 必须抛 `GenerationBuildError` |

增量约束：

1. `transform/` 不新增二进制，只用 `samples/` 里已有的样本组合，避免体积重复。
2. `templates/` 新增模板必须同时补 `template-data.json` 条目与 `expected/*.expected.json`，否则渲染测试无法断言。
3. `cases/` 的数量列（章节/表/页）必须与 JSON 内结构一致，测试会逐项核对。
