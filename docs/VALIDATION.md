# TestDelta 0.2.0 实测记录

日期：2026-12-26（本地）。环境：Windows，Python 3.12.14，Git 2.56.1.windows.2，pytest 9.2.0。以下只记录实际执行结果；未测范围在末尾单列。

## 1. 自动化测试：75 项通过

原测试使用了预先安装 pytest 的开发环境；以下为在本仓库根目录、同等 Python 环境下的通用复现命令。`-o addopts=''` 避免测试进程受项目默认静默选项干扰：

```bash
python -m pytest -q -o addopts=''
```

最终提交后的完整结果：`75 passed in 69.51s (0:01:09)`，退出码 `0`。原始日志：`artifacts/final-pytest-020.log`（本地产物，不入版本控制）。

### 1.1 原静态规则回归

原 52 项全部保留并通过；唯一修改的旧断言是把首条报告的 `schema_version` 期望从 `"1"` 更新为 `"2"`，并增加 `execution is None`。事实、线索、正常对照、配置、解析限制、不完整报告、只读探针和稳定 JSON 的断言均未放宽。

### 1.2 新增 23 项真实执行与回执测试

新增测试实际启动 pytest 子进程（通过源码或安装环境中的 Python 模块入口），并在隔离临时仓库中核对报告、回执与退出码：

- **真实通过**：2 个通过测试得到 `passed=2`、`failed=errors=skipped=xfailed=xpassed=0`、进程与会话退出状态均 `0`，`verdict=passed_with_evidence`、`status=clear`、退出码 `0`；`verify --json` stdout 是单个完整 JSON，pytest 输出在 stderr；保存后 `check --receipt --json` 再次得到同一回执哈希和计数。
- **真实失败**：1 通过、1 失败 → 进程退出码 `1`，`execution.exit_code=1`、`tests_failed`、`verdict=tests_failed`、报告退出码 `1`，保存回执同样回读为失败证据。
- **收集错误**：测试文件导入不存在的模块 → pytest 报告 `errors >= 1`、`test_errors`，报告退出码 `1`；没有被当成通过。
- **skip/xfail/xpass**：全部跳过得到 `no_tests_executed`；仅 xfail 得到 `no_tests_executed`；1 个 xfail、1 个非严格 xpass、1 个真实通过时计数为 `passed=1,xfailed=1,xpassed=1`，仍可有效通过；表明这些分类没有冒充普通通过数。
- **无测试/runner 失败**：仓库只有文档、未收集到测试时 pytest 进程与会话状态 `5`，捕获仍存在、`counts.collected=0`，同时报告 `runner_failed` 与 `no_tests_executed`，`verdict=runner_failed`。
- **采集缺失**：在命令中禁用 TestDelta 采集插件后，真实 pytest 正常跑完且退出 `0`，但证据为 `capture_missing`、`counts=null`、`ok=false`、退出码 `1`。
- **回执篡改/损坏**：修改已保存回执的通过数为 999 而不更新外层哈希 → `receipt_corrupt`、退出码 `1`，保留记录的数值供审阅；非 JSON、数组、坏 SHA-256 格式、未知 `receipt_version` 等不可读为回执的输入从 CLI 退出 `2`。
- **基线不匹配**：在相同源码树的空提交之后使用旧基线的有效回执 → 源码摘要仍匹配当前工作区，但 `base_matches=false`、`receipt_base_mismatch`、退出码 `1`。
- **源码过期**：保存通过回执后修改测试文件增加注释（静态无发现）→ `source_matches_target=false`、`receipt_source_stale`、退出码 `1`。
- **运行中改源**：测试体内在仓库根新增未忽略的 `during-run.txt` → 实际 `passed=1`、pytest 退出 `0`，但 `source_stable_during_run=false`、`source_changed_during_run`、退出码 `1`；目标摘要匹配运行后的新源码但证据仍不可采信。
- **静态发现不抵消**：基线测试有两个断言，最终工作区保留一个并真实跑通 → 执行 `ok=true`、`passed=1`，仍报告 `TD-F003`、`status=findings`、退出码 `1`。
- **回执路径边界**：仓库中未忽略的新路径、已跟踪文件作为 `--save-receipt` 目标时，在 pytest 启动前退出 `2`，测试体内写标记的 canary 从未运行；`.gitignore` 下的新嵌套 ignored 路径成功保存并在 `check --receipt` 后仍有效，目标摘要不受该文件影响。
- **命令与启动边界**：`python -c ...` 非白名单命令退出 `2` 且标记未写入；不存在目录下的 `pytest.exe` 启动失败退出 `2` 且不产生回执；真正相邻的 `pytest.exe` 控制台入口配合 `-- tests/test_math.py` 位置分隔符成功得到 2 通过。
- **内部判定单测**：构造有效密封回执使 pytest 会话状态 `1` 与进程退出 `0` 不一致 → `capture_inconsistent`；再改内容 → `receipt_corrupt`。

## 2. 实测中发现并修复的问题

1. **取证超时的根因**：本机 `TEMP/TMP` 指向一个不可写的用户临时目录，Python 写探针得到 `PermissionError [Errno 13]`；同时 `tempfile.mkdtemp` 在该目录可能长期阻塞，`tempfile.gettempdir()` 回退到了工程当前目录。若把 pytest cache 或临时文件放进目标仓库，会把工具自身产物误判成源码变化。修复：直接以唯一普通文件探测真实写权限，使用规范化长路径，选择仓库外可写父目录（常规临时目录不可用时回退到被审仓库父目录外的临时兄弟目录），将 capture、pytest `cache_dir` 和子进程 `TMP/TEMP/TMPDIR` 隔离，禁用字节码写入，并保留测试故意写出的仓库内文件作为证据。修复后每次真实取证都能完成并清理临时目录。
2. **选项注入位置**：pytest 的 `cache_dir` 选项改为在用户参数之前注入，用户显式覆盖仍优先，且用户用 `--` 分隔测试路径时不会被追加选项误当成节点 ID。JSON 模式同时捕获子进程 stdout/stderr 后依次转写到 `sys.stderr`，保证 capsys 等调用环境也不污染 stdout 的 JSON。
3. **回执结构校验**：首轮真实回读发现校验器误把 `source.head` 的提交哈希按 64 位而非 40 位检查，导致 `check --receipt` 以 `2` 拒绝自己生成的合法回执。已按 64 位 before/after 摘要与 40 位十六进制提交哈希分别校验，同时加强十六进制字符与 runner 版本类型校验；真实回执回读通过。

## 3. 构建、安装与入口冒烟

以下命令假定当前环境已安装 `build` 与构建依赖；历史测试构建了 wheel，安装到工程自己独立的 `.venv`；未联网拉取新依赖：

```bash
python -m build --wheel --no-isolation
.venv/Scripts/python.exe -m pip install --no-index --no-deps --force-reinstall dist/testdelta-0.2.0-py3-none-any.whl
.venv/Scripts/testdelta.exe --version
```

实际：`Successfully built testdelta-0.2.0-py3-none-any.whl`；首次安装从 `0.1.0` 升级，最终提交重建后又强制重装最终 wheel，日志为 `Successfully installed testdelta-0.2.0`；入口输出 `testdelta 0.2.0`；导入位置为 `.venv/Lib/site-packages/testdelta/__init__.py`，`importlib.metadata.version` 为 `0.2.0`。wheel 为 `dist/testdelta-0.2.0-py3-none-any.whl`，SHA-256：`ae52c1e65933a2fc73426a54a813c834fce3310e24268707750058ff9945eba9`。

最终干净提交重建后的原始日志：`artifacts/build-020-final.log`、`artifacts/install-020-final.log`。

## 4. segreport 临时副本上的真实执行取证

原仓库 `../segreport` 只读使用；先核对 HEAD `e354ce0bf774a1912c8024e2e50602ac0bce2eca` 与空工作区，再本地克隆：

```bash
git clone -q ../segreport .dogfood/report-copy
.venv/Scripts/testdelta.exe verify --repo .dogfood/report-copy --base HEAD \
  --save-receipt artifacts/segreport-receipt.json --json \
  -- python -m pytest -q
.venv/Scripts/testdelta.exe check .dogfood/report-copy --base HEAD \
  --receipt artifacts/segreport-receipt.json --json
```

两条命令都用安装后的 0.2.0 入口执行，临时副本只用于本次人工验证。实际结果：

- `verify` 退出码 `0`，stdout 为合法 schema 2 JSON，`status=clear`、`complete=true`、事实/线索/限制均 `0`。pytest 子进程退出 `0`；`execution` 为 `verdict=passed_with_evidence`、`ok=true`、`exit_code=0`。
- 真实计数：`collected=266, passed=266, failed=0, errors=0, skipped=0, xfailed=0, xpassed=0`；runner `pytest 9.2.0`，命令 argv 哈希 `48932ae5beced8f4f6764d88e059091d77a717de5ae68d6e9099b96ec447510e`。
- 回执外层哈希/密封值 `340b30a2f08a03d8515fef85bdd803dc37225513706290a9db7bd86f8ce604fd`；回执文件自身 SHA-256 `8969aa626ce8969ae2d5f9207077a8ff386f0e62ff9f16d539b1b145f607f319`。
- 回执 UTC 时间 `2026-12-25T19:58:29.542Z` 至 `2026-12-25T19:59:06.528Z`，持续 `36985 ms`；`base_commit=e354ce0bf774a1912c8024e2e50602ac0bce2eca`，运行前/后源码摘要相等，`source.head` 为该提交，`pytest.exit_status=process.exit_code=0`。
- 保存后 `check --receipt` 不重跑 pytest，退出码 `0`；回执密封值、真实计数、`base_matches=true`、`source_matches_target=true`、`source_stable_during_run=true`、`verdict=passed_with_evidence` 与 verify 一致。
- 独立重算规范化回执 body 的 SHA-256 与外层一致；原始回执字节不含 `report-copy`、盘符前缀、`segreport` 等绝对路径、仓库名或可执行路径。回执仅含基线提交、源码摘要与时间/哈希/计数，不含参数原文、源码或环境。
- verify 与 check 后临时副本 `git status --short` 及 `--ignored` 清单均为空（pytest 自身的缓存/临时写入均被隔离）；原 segreport 的 `git status --short` 行数始终为 `0`。原始报文的 stdout/stderr、回执与哈希记录在忽略目录 `artifacts/segreport-*`。
- 验证完毕删除 `.dogfood`，确认目录不存在。该结果证明安装入口在真实 266 项测试上能完成采集与回读，**不是**自然发生的测试弱化统计，也不是外部用户需求或付费验证。

## 5. 尚未验证与限制

- 只在 Windows + Python 3.12.14 实跑；声明支持 Python ≥ 3.10，但 Python 3.10 的 `tomli` 分支、Linux/macOS、其他 pytest 版本与 pytest 配置组合未实机验证。
- 构建与测试使用已有开发环境工具；工程 `.venv` 的运行时 wheel 安装成功，但未声称在该 `.venv` 内从公网成功安装全部开发依赖。
- 回执摘要只验证一致性与完整性线索，不是数字签名；拥有运行权限的测试代码可主动改写采集文件或伪造内容。`verify` 不是沙箱，不限制被测试代码的文件/网络/进程权限。
- 源码摘要按设计忽略 Git 忽略文件、符号链接及已删除项，不覆盖瞬时改后恢复或仓库外状态；不自动清理被测测试自身副作用。
- 只有静态和真实 pytest 执行两个证据层。不保证测试本身覆盖需求、没有误报或能发现所有隐蔽弱化；未接入 DSH、HTML 报告、自动修复、CI、云存储或付费服务。
- 私有 GitHub 仓库 `https://github.com/Archon033/testdelta` 的本里程碑提交与 `v0.2.0` 标签见仓库历史；未发布到 PyPI，未注册商标。
