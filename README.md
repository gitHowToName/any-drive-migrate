# any-drive-migrate — Windows 通用磁盘内容迁移工具

把 Windows 上任意目录中的应用数据、开发环境、用户资料或缓存，安全地从一块磁盘迁移到另一块磁盘；自动检测旧路径引用，并可选择「统一改写引用」或「在原位置保留快捷方式 / Junction」，避免搬家之后软件找不到数据。

> **English summary**: A general-purpose Windows disk-content migration tool built on the Python standard library. It browses directory trees lazily with recursive size and creation-time columns, preserves relative paths for multi-select migrations, detects references across config files / registry / environment variables / shortcuts, and offers two strategies: rewrite all references (recommended) or leave a Junction / shortcut at the origin. Preflight checks, SHA256 verification, snapshots, guarded cleanup, GUI (tkinter) and CLI are included, with Chinese / English output in both interface and logs.

---

## 与 `gitHowToName/workbuddy-migrate` 的关系

本工具脱胎于 `gitHowToName/workbuddy-migrate` 的通用化重构，两者独立维护、互不混合：

- **原项目**：专注迁移 WorkBuddy 的专属数据目录，针对该应用的启动参数与环境变量做了深度定制。
- **本工具**：面向任意磁盘内容，不绑定特定应用。可以迁移 `C:\Users\<用户名>\AppData\Local\SomeApp` 下的应用数据、Python 环境、游戏存档、资料库等任意目录组合，支持多选后按相对层级整体搬迁。
- **继承**：沿用原项目「不删源数据、占用预检、状态快照、可回滚、备份清理多重护栏」的安全设计，并补充目录懒加载浏览、依赖自动检测与两种引用处理策略。

---

## 功能特性

- **层叠浏览与体积统计**：默认展示当前一层条目，展开文件夹时按需懒加载下一层；每行显示类型、大小（含子目录递归大小）、创建时间、修改时间与文件数。统计使用 Win32 `FindFirstFileExW` 高速枚举并 4 线程并行，每个目录独立时间预算；结果严格区分「计算中…」「≥ 下限（统计中）」「无权限」「精确值」四种状态，不把未完成的半截数字或权限拒绝误报成 `0 B`。
- **多选保持相对层级**：同时勾选多个文件夹或文件，迁移后在目标根目录原样还原相对路径；GUI 实时预览「旧路径 → 新路径」映射和合计体积。
- **依赖与注册表自动检测**：扫描配置文件、注册表、环境变量、快捷方式中对旧路径的引用，给出命中清单与上下文片段；支持添加额外扫描根目录。
- **两种引用处理策略**：推荐「统一更改引用」，备选「原位置保留快捷方式 / Junction」；前者可额外开启 Junction 兜底。
- **安全护栏**：磁盘空间检查、同盘 / 父子路径冲突检查、目标已存在阻断、活跃进程占用预检、复制跳过重解析点、逐文件 SHA256 校验。
- **状态、回滚与增量同步**：迁移前保存状态与引用快照，支持一键回滚、增量同步与结果校验。
- **回收站 / 永久清除双模式**：备份清理默认只做预演，必须显式 `--confirm` 且通过备份有效性护栏后才删除；GUI 提供「移入回收站」与「永久删除（立即释放空间，需二次确认）」两种模式，CLI 对应 `--permanent`。
- **中英双语**：GUI 侧栏左下角即时切换语言（默认随系统 UI 语言，也可由 `ANY_DRIVE_MIGRATE_LANG` 指定）；日志、GUI 与 CLI 输出保持同一语言，偏好保存在 `%LOCALAPPDATA%\any-drive-migrate\lang.txt`，不写入项目目录。
- **GUI + CLI 双入口**：图形界面适合交互操作，命令行适合脚本化与批量处理；全部仅依赖 Python 标准库。

---

## 两种策略对比

| 对比项 | 统一更改引用（推荐，`rewrite`） | 原位置保留快捷方式 / Junction（备选，`shortcut`） |
| --- | --- | --- |
| 原理 | 将注册表、环境变量、配置文件、快捷方式中的旧路径统一替换为新路径 | 数据搬到新位置，在原位置创建目录联接（Junction）或快捷方式指回新位置 |
| 旧路径是否仍可用 | 一般不可用，依赖程序全部改指新路径 | 可用，旧程序无需感知迁移 |
| 对第三方 / 闭源软件 | 若路径被硬编码在二进制中可能失效 | 兼容性更好，多数程序无感 |
| 对环境变量 / PATH | 会同步更新 | 通常无需改动 |
| 可回滚性 | 依据快照还原引用与数据 | 删除桥接并还原数据即可 |
| 适用场景 | 希望彻底释放旧盘、统一管理路径 | 需要渐进迁移、保证老程序继续运行 |

> 对目录会在原位置建立 NTFS Junction；对单个文件会在原位置建立 `<原文件名>.lnk` 快捷方式（Windows 要求 `.lnk` 扩展名）。
> 「统一更改引用」策略下还可勾选「同时保留 Junction / 快捷方式兜底」，兼顾彻底迁移与旧路径兼容。

---

## 环境要求

- Windows 10 / 11（64 位）
- Python 3.9 及以上；GUI 模式需要 Python 自带的 `tkinter`（安装时勾选 tcl/tk）
- 仅依赖 Python 标准库，无需 `pip install`
- 迁移系统级配置或受保护目录时，请以管理员权限运行

---

## 文件清单

主目录仅保留启动器、说明与许可证，其余按职责分层：

| 路径 | 说明 |
| --- | --- |
| `RUN-GUI.cmd` | 图形界面启动器，自动查找带 tkinter 的 Python |
| `RUN-CLI.cmd` | 命令行启动器，透传全部参数 |
| `core/` | 核心引擎：`constants.py`、`models.py`、`paths.py`、`disk_browse.py`、`discovery.py`、`env_process.py`、`links.py`、`refs.py`、`variants.py`、`state.py`、`migrator.py`、`cleanup.py`、`i18n.py` |
| `gui/` | 图形界面：`app.py`、`sidebar.py`、`i18n.py`、`theme.py`、`statusbar.py`、`actions.py`、`disks.py`、`plans.py`、`utils.py` 与 `views/`（浏览、依赖、日志、校验四个视图） |
| `scripts/` | 命令行入口：`cli.py`、`cli_commands.py`、`cli_format.py`、`cli_helpers.py`、`i18n_cli.py` |
| `tools/` | `selftest.py` 沙箱自测、`privacy_check.py` 隐私自检 |
| `assets/` | 应用图标（`app.ico`、`app.png`） |
| `README.md` / `LICENSE` / `.gitignore` | 说明、MIT 许可证与忽略规则 |

---

## 快速开始

### 图形界面

双击 `RUN-GUI.cmd`（或在命令行执行 `RUN-GUI.cmd`）：

1. 选择浏览根目录或目标磁盘，默认展示该目录一层条目；展开文件夹即可加载下一层并查看递归大小与创建时间。
2. 勾选要迁移的条目，底部列表实时显示相对路径、大小与迁移映射。
3. 切换到「② 依赖检测」，点击扫描依赖，查看注册表、配置文件与环境变量中的旧路径命中。
4. 选择策略（默认「统一更改引用」，可切换为「保留快捷方式 / Junction」），预检通过后开始迁移。
5. 在「④ 验证 / 回滚 / 清理」中执行校验、增量同步、回滚或备份清理。

侧栏左下角「中文 / EN」可随时切换界面与日志语言；运行中按钮自动禁用，避免并发操作破坏状态。侧栏同时显示源盘 / 目标盘使用率概览。

### 命令行

```cmd
RUN-CLI.cmd disks
RUN-CLI.cmd list "C:\Users\<用户名>\AppData\Local\SomeApp"
RUN-CLI.cmd scan --root "C:\Users\<用户名>\AppData\Local\SomeApp" --items "Config" --items "Cache"
RUN-CLI.cmd privacy
RUN-CLI.cmd selftest
```

也可直接调用 `python scripts/cli.py <子命令>`；追加 `--lang zh` 或 `--lang en` 指定输出语言，`--verbose` 输出详细日志，`--json` 获取结构化结果。

#### plan.json 示例

将以下内容保存为 `plan.json`（路径请替换为实际值）：

```json
{
  "root": "C:\\Users\\<用户名>\\AppData\\Local\\SomeApp",
  "target_root": "D:\\Migrated\\SomeApp",
  "selections": [
    {
      "source": "C:\\Users\\<用户名>\\AppData\\Local\\SomeApp\\Config",
      "relative": "Config",
      "is_dir": true
    },
    {
      "source": "C:\\Users\\<用户名>\\AppData\\Local\\SomeApp\\Cache",
      "relative": "Cache",
      "is_dir": true
    }
  ],
  "strategy": "rewrite",
  "create_junction": false,
  "rewrite_refs": true,
  "extra_roots": []
}
```

`strategy` 取 `rewrite`（统一改写，推荐）或 `shortcut`（保留快捷方式 / Junction）；`extra_roots` 可列出需要额外扫描依赖引用的目录，会在默认配置目录之前优先扫描。GUI 中对应「② 依赖检测 → 额外扫描根目录」，多个路径用分号分隔。

执行迁移与后续维护：

```cmd
RUN-CLI.cmd migrate --plan plan.json
RUN-CLI.cmd verify --plan plan.json
RUN-CLI.cmd resync
RUN-CLI.cmd rollback
RUN-CLI.cmd cleanup
RUN-CLI.cmd cleanup --confirm
RUN-CLI.cmd cleanup --confirm --permanent
```

---

## 安全设计

1. **不删源数据**：迁移阶段采用完整复制 + SHA256 校验，保留源目录与原文件，直到确认新位置完整可用；保留 Junction 策略下原位置仍有访问入口。
2. **链接不穿越**：扫描、统计与复制均跳过 Junction / 符号链接（robocopy 等效 `/XJ`），并通过读取重解析点目标（Junction）与解析 `.lnk` 目标核验链接实际指向，防止把已迁移的目标盘内容反向卷入清理。
3. **占用预检**：扫描当前运行进程，发现源路径被占用时提示先关闭相关程序，避免复制出不一致的文件。
4. **冲突阻断**：拒绝父子路径重叠、目标落在源目录内、目标已存在等危险计划；多选按降序 cutover，避免父子项互相覆盖。
5. **状态与快照**：预检通过后、复制开始前记录 `state.json`（预检失败不会覆盖上一次成功迁移的状态），保存路径映射、备份位置与引用修改前后 SHA256，供后续校验、增量同步与回滚使用。
6. **清理多重护栏**：`cleanup` 默认只做预演；必须显式加 `--confirm`，并核对备份目录存在且状态匹配后才允许清理。默认移入回收站；加 `--permanent` 或在 GUI 中选择永久清除时会二次确认并立即释放空间。
7. **隐私与自测**：发布前运行 `python tools/privacy_check.py`（或 `RUN-CLI.cmd privacy`）检查真实身份信息；`python tools/selftest.py`（或 `RUN-CLI.cmd selftest`）在隔离沙箱中验证 262 项核心、统计、清理、加固与启动器断言，不触碰任何真实数据。

---

## 常见问题

**Q：迁移后某个软件提示找不到数据？**
A：先运行 `RUN-CLI.cmd verify --plan plan.json` 核对目标数据；若使用「统一更改引用」策略，请检查该软件是否有未被扫描到的自定义配置路径，必要时补扫额外目录；也可回滚后改用「保留 Junction」策略。

**Q：为什么预检提示目标可用空间不足？**
A：迁移需要容纳完整副本，建议目标盘预留大于源数据体积的空间，并清理临时文件后重试。

**Q：可以只迁移部分子目录吗？**
A：可以。GUI 中多选所需条目，或在 `plan.json` 的 `selections` 中列出对应 `relative` 相对路径；目标目录会原样保留这些相对层级。

**Q：单个文件名含 emoji 时迁移失败怎么办？**
A：Windows 自带的快捷方式 COM 组件不支持含 emoji 等扩展字符的路径，为这类文件创建 `.lnk` 会失败并自动还原原文件（数据不会丢失）。可把该文件所在目录整体迁移（目录使用 Junction，不受影响），或选用「统一更改引用」策略并取消「同时保留 Junction / 快捷方式兜底」。

**Q：迁移需要联网或安装第三方库吗？**
A：不需要。核心、界面与命令行均仅使用 Python 标准库。

**Q：语言偏好、日志和状态文件保存在哪里？**
A：状态与备份在 `%LOCALAPPDATA%\any-drive-migrate\`，日志在 `%TEMP%\any-drive-migrate.log`，语言偏好在 `%LOCALAPPDATA%\any-drive-migrate\lang.txt`，均不会写入项目源码目录。

---

## 许可证

MIT License，详见 [LICENSE](LICENSE)。Copyright (c) 2026 Hy4flash。

## 致谢

感谢 [`gitHowToName/workbuddy-migrate`](https://github.com/gitHowToName/workbuddy-migrate) 打下的安全迁移地基——「不删源数据、预检、回滚、清理护栏」这套四件套实在太靠谱，让我们敢把「搬家」这件事做得既胆大又心细；也感谢每一位愿意先点「预演」再点「确认」的用户，你们让数据安全多了一道最温柔的保险。愿每一次换盘都像一次靠谱的搬家：箱子上的 Label 贴得清清楚楚，东西一件不丢，老地方也还能顺手找到门牌号。
