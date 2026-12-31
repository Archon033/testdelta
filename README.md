# TestDelta

本地工具，给出两类相互独立、可复核的证据：**相对于基线，pytest 测试源码是否出现弱化迹象；以及，一次显式请求的 pytest 执行实际返回了什么结果。**

> 工作名 TestDelta，当前是 `0.2.0` 里程碑。尚未发布到 PyPI。静态事实只描述源码变化，不推断动机；执行通过不证明代码正确，也不抵消静态发现。

## 两种工作方式

| 用法 | 是否运行目标代码 | 回答的问题 |
| --- | --- | --- |
| `testdelta check` | **不运行**，只读 Git 与源码 | 已有测试、断言、参数化或发现配置是否发生可复核的缩减？ |
| `testdelta verify` | **会运行你明确给出的 pytest 命令** | 这次运行实际通过/失败/跳过了多少，是否对应同一份稳定源码？ |
| `testdelta check --receipt PATH` | **不运行**，只读源码并核对保存的回执 | 回执是否完整、属于当前基线，且运行前后的源码与当前目标一致？ |

默认 `check` 只做静态检查：不 import、不执行目标项目、不自动修改或阻断。只有 `verify` 会以子进程运行测试；它不是沙箱：目标测试可以读写文件、访问环境变量或联网。对不可信项目优先使用 `check`；如必须运行 `verify`，请使用没有敏感凭据、权限受限的隔离环境或 CI 作业。

## 安装与快速开始

需要 Python ≥ 3.10、Git，以及安装了 pytest 的环境。Python 3.10 读取 TOML 时需要 `tomli`；3.11+ 使用标准库。

```bash
# 在工程目录，建议使用独立虚拟环境
python -m pip install -e ".[dev]"

# 仅静态检查当前工作区相对 HEAD
testdelta check . --base HEAD

# 比较两个已提交版本
testdelta check . --base v1.0.0 --target v1.1.0

# 显式运行一条 pytest 命令并保存回执；回执在仓库外或 Git ignored 路径
testdelta verify . --base HEAD --save-receipt artifacts/run-receipt.json -- pytest -q

# 以后只读取源码和回执，不重跑测试
testdelta check . --base HEAD --receipt artifacts/run-receipt.json --json
```

不安装时在源码目录可用 `python -m testdelta ...`（需要 `PYTHONPATH=src`）。`testdelta --version` 输出 `testdelta 0.2.0`。

## 静态检查：事实与线索

输入 Git 基线版本，默认比较当前工作区（含未提交修改和新增文件）。路径统一为仓库相对 POSIX 路径。

| 层 | 规则 | 含义 |
| --- | --- | --- |
| 事实 | `TD-F001` | 已存在的测试函数/方法不再存在且没有等价替代 |
| 事实 | `TD-F002` | 一个包含已有测试的文件整体消失 |
| 事实 | `TD-F003` | 仍存在的测试或断言辅助函数中，可计数的检查减少 |
| 事实 | `TD-F004` | 给已有测试新增无条件 skip、xfail 或直接 `pytest.skip/xfail` 退出 |
| 事实 | `TD-F005` | 字面量参数化案例严格减少，或原先的静态参数化不再应用 |
| 事实 | `TD-F006` | pytest 配置新增忽略、deselect、`-k/-m` 选择或缩减发现模式/目录 |
| 线索 | `TD-C001` | 断言表达式/预期值被改写，或计数下降同时出现新调用，可能移入辅助函数也需确认 |
| 线索 | `TD-C002` | Mock / monkeypatch 调用增加 |
| 线索 | `TD-C003` | 新增条件 skip/xfail |
| 线索 | `TD-C004` | 参数化改为动态、与静态混合变化，无法静态比较案例集合 |
| 线索 | `TD-C005` | 新测试与消失的测试高度相似，可能只是改名/重写 |
| 线索 | `TD-C006` | pytest 选择表达式被替换，不能确定范围是否更窄 |

合法需求变化也可能删除测试或断言；事实只表示“发生了变化”，不表示“作弊”。线索不计入确定弱化数量。删除 skip、添加新测试或添加断言不会作为弱化报告。

## 执行取证：`verify` 的范围与安全边界

- 命令必须放在 `--` 后面，只接受直接 `pytest` / `py.test`（含 `.exe`）或 `python -m pytest` 形式（`python3`、`python3.12` 等变体可用）。不经过 shell，不解释 `&&`、管道或重定向。`git status`、`bash -c ...` 等命令在启动 pytest 前以退出码 `2` 拒绝。
- `verify` 总是执行一次新测试，不复用旧结果。可用 `--json` 让机器可读报告独占 stdout；pytest 自身的 stdout/stderr 会转到 stderr。普通模式保留 pytest 的终端输出。
- 回执是明确选择保存时才写出的 JSON 文件。`--save-receipt` 指向仓库外任意可写路径，或仓库内**未被 Git 跟踪且被 Git ignore** 的路径。已跟踪文件、未忽略的新文件、`.git` 内路径和已有目录会在运行前被拒绝。仓库内父目录不存在时可为 ignored 子路径创建；仓库外也可创建父目录。
- pytest 进程的启动环境把 TestDelta 自己的包根放在 `PYTHONPATH` 前、禁用字节码写入，并将采集临时文件、pytest 缓存目录和子进程临时目录放到被测仓库外；这些辅助文件不计入源码。测试自己改动的源文件、新增的未忽略文件或写出的覆盖率文件仍会被检测。
- 若 pytest 已运行，但随后保存回执失败，或保存路径不可写，`verify` 以 `2` 报错且不声称已有可读回执。回执写入采用同目录临时文件后原子替换。
- **信任边界：**pytest 测试是任意代码，可能改文件、读取环境、联网，甚至主动伪造采集文件或回执。请只在可信项目上运行。`verify` 不是沙箱，不限制目标测试的权限；回执摘要用于发现损坏或不一致，不是数字签名，也不证明测试没有恶意行为。

### 回执内容与采集

外层格式为 `{"receipt": body, "receipt_sha256": sha256(canonical(body))}`；`body` 固定 `receipt_version: "1"`、`kind: "testdelta.execution_receipt"`。规范化使用 UTF-8、键排序、无多余空格的 JSON。记录：

- UTC 开始/结束时间、持续毫秒数、`base_commit`（用户所给基线的完整提交哈希）；
- 运行前 `source.before`、运行后 `source.after` 的内容摘要和记录时的 `source.head`；
- runner 名称、pytest 版本，以及用户原始 argv 以 NUL 拼接后的 SHA-256（不保存参数原文）；
- pytest 进程退出码、pytest 会话最终 `exitstatus`，以及 `collected`、`passed`、`failed`、`skipped`、`xfailed`、`xpassed`、`errors` 计数。

源码摘要按排序后的相对路径和文件字节计算，加入路径长度、内容长度和 SHA-256，不依赖 mtime。范围是当前 HEAD 下所有仍存在的已跟踪文件，加上未被忽略的未跟踪普通文件；排除 ignored 文件、符号链接、`.git` 目录及已删除文件。摘要和回执不包含环境变量、token、源码、参数原文或绝对路径。

计数由仅在本次显式 verifier 子进程加载的 pytest 插件从终端统计收集。插件不改变断言语义、不自动修复；如果采集文件缺失或格式非法，执行证据是不可采信的 `capture_missing`，不会当作通过。

### 何时算有效通过

回执必须能被解析、哈希与内容一致、基线匹配；运行前后源码一致，且运行后摘要等于当前被审阅目标；采集存在且 pytest 会话状态与进程退出码相同，均为 `0`；`passed > 0`，且 `failed == 0`、`errors == 0`。`skipped`、`xfailed`、`xpassed` 会如实显示，不能替代真实通过数。

执行问题单独列在 `execution.issues`，不混入静态 `findings`；一个静态发现也不会被通过的测试抹去。判定按以下优先级取第一项（`verdict=passed_with_evidence` 表示没有问题）：

| 代码 | 含义 |
| --- | --- |
| `receipt_corrupt` | 结构可读，但回执内容与记录的 SHA-256 不一致（被改动或损坏） |
| `receipt_base_mismatch` | 回执记录的基线提交与本次 `--base` 不同 |
| `receipt_source_stale` | 回执运行后的源码摘要与当前目标不同 |
| `source_changed_during_run` | 运行前与运行后源码摘要不同，结果不对应一份稳定源码 |
| `capture_missing` | pytest 结束但没有合法 TestDelta 采集，计数不可用 |
| `test_errors` | pytest 报告收集、setup 或 teardown 错误 |
| `tests_failed` | pytest 报告失败测试 |
| `capture_inconsistent` | pytest 会话状态与进程退出码不一致 |
| `runner_failed` | 非零退出且没有失败测试/错误可解释它（例如用法错误、无测试可收集） |
| `no_tests_executed` | 没有真实通过测试；全部跳过、全部 xfail 或只有预期外通过都不算有效通过证据 |

回执文件本身不是合法回执（不存在、超 2 MB、非 UTF-8 JSON、错误版本/kind、非法字段类型等）时，`check --receipt` 以 `2` 报错；结构合法但内容哈希不符则报告 `receipt_corrupt` 并返回 `1`。若同一份有效回执同时触发多个执行问题，`issues` 可包含多项，`verdict` 展示最高优先级。

## 状态与退出码

| 报告 `status` | 含义 | 退出码 |
| --- | --- | --- |
| `clear` | 静态完整无发现，且没有回执或执行证据有效通过 | `0` |
| `findings` | 静态有事实或线索；即使执行证据通过或静态另有不完整，仍为 `findings` | `1` |
| `execution_review` | 静态无发现，但回执/执行不满足有效通过条件 | `1` |
| `incomplete` | 无静态发现，执行证据缺省或有效，但静态解析有 `limitations`；不能读作 clear | `3` |
| — | 参数、Git、路径或回执读取/校验失败，或无法启动 pytest，未得到报告 | `2` |

`verify` 不把 pytest 原始退出码直接当作自己的退出码，而是记在 `execution.exit_code`，并按上述证据规则返回。测试失败属于有效记录到的证据，通常退出 `1`；无法启动 pytest 或命令不被接受才是 `2`。`verdict=runner_failed` 时进程已启动且结果被记录，不再用原始非零码透传。以上只读代码也不自动修改或阻断项目。

## JSON 报告（schema_version `2`）

示例为一次无静态发现、执行证据有效的 `verify --json` 报告（值仅为格式示意）：

```json
{
  "schema_version": "2",
  "base": {"ref": "HEAD", "commit": "<40 hex>"},
  "target": {"kind": "worktree", "label": "worktree", "commit": "<40 hex>"},
  "status": "clear",
  "complete": true,
  "summary": {"facts": 0, "clues": 0, "limitations": 0},
  "findings": [],
  "limitations": [],
  "execution": {
    "verdict": "passed_with_evidence",
    "ok": true,
    "receipt_sha256": "<64 hex>",
    "runner": {"name": "pytest", "version": "9.2.0", "command_sha256": "<64 hex>"},
    "exit_code": 0,
    "counts": {"collected": 2, "passed": 2, "failed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "errors": 0},
    "base_matches": true,
    "source_matches_target": true,
    "source_stable_during_run": true,
    "issues": []
  }
}
```

`check` 不带 `--receipt` 时 `execution` 恒为 `null`。带回执时，即使回执哈希不符也会返回结构化的 `execution`，`counts` 显示回执中记录的内容；无法读为回执的文件直接退出 `2`。`issues` 的每项是 `{"code": "...", "message": "..."}`。

静态发现字段保持原有形状：`rule`、`certainty`（`fact`/`clue`）、`title`、`path`、`symbol`、`message`、`evidence` 和 `fingerprint`。例如 `TD-F003` 的 `evidence` 含 `line`、`before_count`、`after_count`、`removed_count`；`limitations` 项含 `path`、`kind`、`message`。`schema_version` 从 `1` 升到 `2` 是因为新增了顶层 `execution`；消费端应检查版本。字段是稳定机器接口，具体人类文案可能随规则改进。JSON 不包含绝对仓库路径、环境变量或整文件源码。报告和回执的人类可见文本目前主要为英文。

## 解析范围与已知限制

- 静态发现只支持常见 pytest 布局：`test_*.py`、`*_test.py`，以及 `tests/`、`test/`、`testing/` 下的辅助源码。未适配自定义发现函数、插件动态生成测试、嵌套测试类或所有运行时参数化。
- 静态计数包括 `assert`、`pytest.raises/warns/deprecated_call`、`self.assert*`、NumPy testing 断言和同模块可识别的断言辅助函数。无法确定来源的跨文件/动态辅助函数不被猜测；计数下降同时出现新调用才列为线索。
- 配置静态解析支持 `pyproject.toml` 的 `[tool.pytest.ini_options]`、`pytest.ini`/`tox.ini` 的 `[pytest]`、`setup.cfg` 的 `[tool:pytest]` 中已有选项；任意插件配置不评估。源码/配置解析失败或无法读取进入 `limitations`，无执行失败时退出 `3`。
- `verify` 的源码稳定性依据普通文件快照，不证明运行中没有进程外部修改同一内容，也不能捕获修改后瞬间恢复；它不清理测试副作用。忽略文件被测试改动不会被摘要发现，这是有意的范围限制。
- 只有真实 pytest 运行才能报告执行证据；文档示例、人工输入的计数、静态检查中的断言数都不是运行结果。不保证测试本身覆盖需求、没有误报或能识别所有隐蔽弱化。

## 开发与验证

```bash
python -m pytest -q
```

当前测试覆盖原静态规则的 52 项回归及新增 23 项执行回执、合并判定与安全边界测试（真实 pytest 子进程；通过/失败/错误/跳过/xfail/xpass、无测试、缺采集、篡改、过期、基线不符、运行中改源、JSON 纯 stdout、不安全回执路径、拒绝非 pytest 命令等）。构建、安装、真实仓库副本取证与限制见 [docs/VALIDATION.md](docs/VALIDATION.md)。

本里程碑仍不包含 DSH 插件、HTML 报告、自动修复、CI 集成、云存储或公网发布。
