# 记忆库(Obsidian Vault)

这是一个面向 AI agent 的长期记忆库,人类也可在 Obsidian 中浏览编辑。任何在本目录开工的 agent(Claude Code / Codex / ZCode / 其他),请遵守:

## 开工时(按需加载,不要一次全读)

1. 读 `Index.md` —— 总索引,每条记忆一行摘要 + 链接,据此判断哪些笔记与当前任务相关
2. 只读相关笔记的正文
3. 需要了解分类体系与读写规则时,读 `meta/vault-organization.md`
4. 需要按问题找相关记忆时,用 `python3 meta/memory_cli.py recall "<问题>"`(结果带依据和到达路径;接入了会话钩子时,相关记忆会在每次提问前自动注入)

## 写入规则

- 新记忆按类型放入对应文件夹:
  - `Entities/` 语义记忆 —— 人、项目、工具、环境、资料「是什么」
  - `Sessions/` 情景记忆 —— 带日期的事件、状态快照、阶段报告
  - `Patterns/` 程序记忆 —— 可复用的做法、协作偏好、流程规则
  - `Mistakes/` 踩坑记录 —— 已知坑、工具限制、错误与修复
  - `Decisions/` 决策记录 —— 问题→选项→决定→理由(ADR 风格)
- frontmatter 必带:`title`、`description`(一句话)、`tags`、`folder`、`source`、日期字段
- 正文用 `[[wikilink]]` 关联其他笔记;笔记文件名 = 唯一英文 slug
- 写入或修改后,在库根目录运行 `python3 meta/rebuild_index.py` 重建 `Index.md`(索引是派生物,可随时重建)
- 禁止删除不相关笔记;纠正旧记忆用「追加更新 + 日期」而不是静默改写
- 决策类新笔记按 `问题→选项→决定→理由` 四节起稿(参考 Entities 里的样例风格)
- 新增记忆优先用 `python3 meta/memory_cli.py remember --title <英文slug> --folder <文件夹> --desc "<一句话>" --text "<内容>"`:自动去重,已知的事实跳过并报出处,新事实追加到所属笔记或新建,并重建 `Index.md`
- 两篇笔记之间有明确的因果、时间承接、替代或相似关系时,用 `python3 meta/memory_cli.py link <源slug> <目标slug> <类型> "<为什么>"` 记一条带类型的边(supersedes 会联动给旧笔记打失效标注)
- 常驻偏好清单在 `meta/resident-memory.md`:勾选进清单的笔记,其摘要会在每次会话开工时自动注入;调整常驻集合直接增删该文件的 `[[slug]]` 即可

(与 `CLAUDE.md` 内容一致,为不同 agent 的约定文件名各放一份。)
