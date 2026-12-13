# 本目录是「上游样例影子库」,不是真实记忆库

这个仓库(checkout)自带一份**样例数据**:十几条 `sample-*` 笔记、一份样例 `Index.md`、
一个空的学习库目录。它存在的目的只是让引擎能在没有真实语料的环境里跑通和演示。

**它不再是默认库根。** 仓库不内置任何机器专属路径:默认库根只能由使用者配置(环境变量 `MEMORY_VAULT_ROOT` / `MEMORY_DEFAULT_VAULT_ROOT`,或本地配置文件 `meta/local_defaults.json`)。

## 现在的定位

| 场景 | 行为 |
|---|---|
| 不设 `MEMORY_VAULT_ROOT`,从本仓库运行 CLI/钩子/MCP | 指向配置好的默认库根(环境变量或本地配置文件),**不再**用本目录的样例数据;什么都没配置就报错留痕 |
| 不设 `MEMORY_VAULT_ROOT`,从真实 vault 侧的软链脚本运行 | 指向真实记忆库(脚本所在库) |
| 显式设 `MEMORY_VAULT_ROOT=<本仓库路径>` | 可以访问,但会打印显式警告、写入 `sample_root` 事件日志,prime 输出里带样例库标识 |
| 显式指定的根不存在或缺少 vault 结构 | 直接报错并留痕(`<仓库>/.memory-runtime/failures.log` 与 `events/*.jsonl`),**不会**悄悄改用别的目录 |

## 为什么要有这个标识文件

引擎用本文件(`SAMPLE_VAULT.md`)判断「这个根是不是样例影子库」:
带标识的根只能被**显式**指定,永远不会被当成默认根或隐式候选。
删掉这个文件,本目录就会重新变成隐式候选——所以别删。

## 手动操作样例库

```bash
# 显式指向样例库(带警告),重建它的样例索引
MEMORY_VAULT_ROOT="$PWD" python3 meta/rebuild_index.py

# 或者用 CLI 的显式参数
python3 meta/memory_cli.py --vault "$PWD" index
```

真实记忆库的结构约定见 `AGENTS.md`;默认根与解析规则见 `README.md` 的「库根解析」一节。
