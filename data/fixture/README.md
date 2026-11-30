# Fixture 数据集目录

> 维护：数据与联调组

本目录存放固定输入样例、转换样例、评测集、预期输出、SHA-256 清单和离线校验工具，用于自动化测试、Agent 效果评测和接口联调。

## 目录结构

```text
data/fixture/
├── README.md
├── hash-manifest.csv
├── verify.ps1
├── samples/
│   ├── *-minimal-v01.*       # 原始基线，保持字节不变
│   ├── *-minimal-v02.*       # 当前真实文档基线
│   ├── md-minimal-v01.md
│   └── badcases/             # 每类格式的风险样例
├── expected/
│   ├── *.expected.json
│   ├── expected-manifest.csv
│   ├── _extract.ps1
│   ├── build-expected.ps1
│   ├── verify-expected.ps1
│   └── README-expected.md
├── cases/
│   ├── generation-*-v01.json  # 从零生成的结构化规格（GenerationSpec）
│   └── generation-cases.csv
├── templates/
│   ├── *-template-v01.*       # 带标记的 OOXML 模板
│   ├── template-data.json
│   ├── template-manifest.csv
│   └── expected/              # 渲染后的客观断言
├── transform/
│   └── transform-cases.csv    # 转换用例：源夹具 + 目标格式 + 断言
└── docs/
    └── minimal-fixtures.md
```

## 职责说明

1. `samples/`：只读的固定格式样例。`v01` 保留原始基线，真实文档升级为 `v02`；`badcases/` 保存风险样例。
2. `hash-manifest.csv`：记录文件路径、SHA-256、大小、格式、分类、预期状态和用途。
3. `verify.ps1`：手工快速校验夹具字节。
4. `expected/`：每个夹具的预期状态、解析特征和格式定位器；risk 失败位置也在 `locators.json` 中固定。
5. `backend/tests/test_fixture_manifest.py` 和 `test_fixture_locators.py`：CI 中校验哈希、版本、正常/风险覆盖、快照和真实解析定位器。
6. `cases/`：从零生成的结构化规格与清单；`transform/`：真实转换用例与断言；`templates/`：带标记的 OOXML 模板与渲染预期。三者由 `backend/tests/test_fixture_workflow.py` 校验。

## 校验命令

```powershell
# 夹具字节校验
powershell -NoProfile -File .\data\fixture\verify.ps1

# 预期结果校验
powershell -NoProfile -File .\data\fixture\expected\verify-expected.ps1

# CI 同款测试
uv run pytest backend/tests/test_fixture_manifest.py
uv run pytest backend/tests/test_fixture_workflow.py
```

## 协作规则

- 已发布样例不得原地修改；需要变更时新增版本并保留旧文件。
- 修改样例后必须同步更新 `hash-manifest.csv`、`expected/locators.json`，并重跑 `build-expected.ps1`。
- 每类格式必须同时保留 normal 与 risk 样例，risk 行必须提供稳定的 `expected_outcome`。
- 提交前运行 `uv run pytest backend/tests/test_fixture_manifest.py`。
- 需要手工排查时运行 `powershell -File .\data\fixture\verify.ps1`。
- 夹具不得依赖网络、绝对路径或外部资源；OOXML 内不得存在 `TargetMode="External"` 的外链关系。
