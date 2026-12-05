# templates/：模板夹具（T70 交付物）

> 对应任务：T70（DI1）补齐转换、模板和生成夹具。
> 本目录存放**带标记的 OOXML 模板**，用于验证 `backend/app/templates` 的解析（`inspect_template`）与渲染（`generate_from_template`）链路。

## 文件

| 文件 | 作用 |
| --- | --- |
| `docx-template-v01.docx` | Word 模板：正文标量、表格单元格、页脚字段、可选块、行内重复块、图片 |
| `xlsx-template-v01.xlsx` | Excel 模板：标量单元格、行级重复块、合计行、单元格图片 |
| `pptx-template-v01.pptx` | PowerPoint 模板：标题/信息/角标文本框、跨文本框重复项、图片 |
| `template-data.json` | 渲染数据与字段映射；`imageFields` 声明哪些字段是相对 workspace 的图片路径 |
| `template-manifest.csv` | 每个模板的 SHA-256、大小、格式、标记数量、重复块名 |
| `expected/*.expected.json` | 渲染后的客观断言：段落文本、表格单元格、图片数量、Sheet 单元格、幻灯片文本 |

## 标记语法（与 `backend/app/templates/parser.py` 一致）

| 写法 | 含义 |
| --- | --- |
| `{{name}}` | 标量字段，字段名匹配 `[A-Za-z_][A-Za-z0-9_.-]*` |
| `{{#if name}}...{{/if}}` | 可选块，值为假时整块移除 |
| `{{#each name}}...{{/each}}` | 重复块，Word/PPT 在段内重复，Excel 按行展开 |
| `{{image:name}}` | 图片字段，值必须是 workspace 内的图片路径 |

## 用法

```powershell
uv run pytest backend/tests/test_fixture_workflow.py -k template
```

测试会：校验清单里的哈希和标记数量、确认模板包内没有 `TargetMode="External"` 外链、把模板渲染到临时目录并与 `expected/*.json` 逐字段比对。

## 注意

1. 模板只依赖 `samples/png-minimal-v01.png` 作为图片，不引用网络或绝对路径。
2. 渲染输出写在 workspace 内（生成器拒绝 workspace 之外的路径），所以测试先复制 `data/fixture` 再渲染。
3. 模板本体变更需要同步 `template-manifest.csv` 的哈希与标记数量，并重跑 `expected` 比对。
