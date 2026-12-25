# any-drive-migrate — Windows 通用磁盘内容迁移工具

把 Windows 上任意目录中的应用数据、开发缓存、用户资料等，安全地从一块磁盘迁移到另一块磁盘，同时自动处理引用路径，避免「搬家之后软件找不到数据」。

## English Summary

A general-purpose Windows disk content migration tool written in pure Python standard library. It lazily browses directory trees, preserves relative paths for multi-select migrations, detects references to the old locations, and offers two strategies: rewriting references in place, or keeping junctions / shortcuts at the original paths. Built-in preflight checks, rollback snapshots and guarded backup cleanup keep your data safe. Both GUI (tkinter) and CLI are provided.

---

## 与 `gitHowToName/workbuddy-migrate` 的关系

本工具脱胎于 `gitHowToName/workbuddy-migrate` 的通用化重构：

- **原项目**：专注迁移 WorkBuddy 的专属数据目录，针对该应用的安装与配置做了深度定制。
- **本工具**：面向任意磁盘内容，不绑定特定应用。你可以迁移 `C:\Users\<用户名>\AppData\Local\SomeApp` 下的应用数据、开发环境缓存、游戏存档、资料库等任意目录组合，并支持多选后按相对路径整体搬迁。
- **继承**：沿用了原项目「不删源数据、占用预检、回滚快照、清理多重护栏」的安全设计思路，并补充了目录懒加载浏览、依赖自动检测和两种引用处理策略。

---

## 功能特性

- **懒加载一层 / 多层大小浏览**：先秒开当前目录一层条目，按需统计子目录大小与文件数，避免大目录卡死。
- **多选保持相对路径**：可同时勾选多个目录或文件，迁移后在目标根目录原样还原相对层级。
- **依赖自动检测**：扫描配置、注册表、快捷方式、环境变量等位置中对旧路径的引用，给出命中清单。
- **两种迁移策略**：统一改写引用，或保留 Junction / 快捷方式作为兼容桥接。
- **安全护栏**：磁盘空间检查、同盘 / 父子路径检查、目标占用检测、进程占用预检。
- **快照回滚**：迁移前保存状态与备份，可一键回滚到迁移前状态。
- **回收站式清理**：备份清理默认只预演，需显式确认，并检查备份有效性后才执行。
- **GUI + CLI 双入口**：图形界面适合交互操作，命令行适合脚本化与批量处理。

---

## 两种策略对比

| 对比项 | 统一更改引用 (`rewrite_refs=True`) | 保留 Junction / 快捷方式 (`create_junction=True`) |
| --- | --- | --- |
| 原理 | 将注册表、配置文件、环境变量、快捷方式中的旧路径统一替换为新路径 | 数据搬到新位置，在原位置创建目录联接（Junction）或快捷方式指回新位置 |
| 旧路径是否仍可用 | 一般不可用，依赖程序全部改指新路径 | 可用，旧程序无需感知迁移 |
| 对第三方 / 闭源软件 | 若路径被硬编码在二进制中可能失效 | 兼容性更好，多数程序无感 |
| 对环境变量 / PATH | 会同步更新 | 通常无需改动 |
| 可回滚性 | 依据备份还原引用与数据 | 删除桥接并还原数据即可 |
| 适用场景 | 希望彻底释放旧盘、统一管理路径 | 需要渐进迁移、保证老程序继续运行 |

> 提示：也可根据实际需求组合使用，或先以「保留 Junction」方式试运行，确认业务正常后再清理旧位置。
> 对目录会在原路径建立 NTFS Junction；对单个文件会在原路径建立 `<原文件名>.lnk` 快捷方式（Windows 要求 `.lnk` 扩展名）。

---

## 环境要求

- Windows 10 / 11（64 位）
- Python 3.9 及以上；GUI 模式需要 Python 自带的 `tkinter`（安装时勾选 tcl/tk）
- 仅依赖 Python 标准库，无需 `pip install`
- 迁移系统级配置或受保护目录时，请以管理员权限运行

---

## 文件清单

| 文件 | 说明 |
| --- | --- |
| `migrate_core.py` | 核心引擎：目录扫描、依赖检测、迁移执行、回滚与清理 |
| `gui.py` | tkinter 图形界面 |
| `cli.py` | 命令行入口（纯标准库） |
| `RUN-GUI.cmd` | 图形界面启动器，自动查找带 tkinter 的 Python |
| `RUN-CLI.cmd` | 命令行启动器，透传全部参数 |
| `tools/privacy_check.py` | 隐私自检脚本，检查项目中的真实身份信息 |
| `README.md` | 本说明文档 |
| `LICENSE` | MIT 许可证 |
| `.gitignore` | 忽略本地运行产物 |

---

## 快速开始

### 图形界面

双击 `RUN-GUI.cmd`（或在命令行执行 `RUN-GUI.cmd`）：

1. 选择源目录与目标磁盘，例如源 `C:\Users\<用户名>\AppData\Local\SomeApp`，目标根目录 `D:\Migrated`。
2. 浏览并勾选要迁移的条目，工具会保留相对路径。
3. 点击扫描依赖，查看旧路径引用命中情况。
4. 选择迁移策略，执行预检后开始迁移。
5. 迁移完成后可使用「校验」「增量同步」「回滚」与「清理备份」。

### 命令行

```cmd
RUN-CLI.cmd disks
RUN-CLI.cmd list "C:\Users\<用户名>\AppData\Local\SomeApp"
RUN-CLI.cmd scan --root "C:\Users\<用户名>\AppData\Local\SomeApp" --items "Config" --items "Cache"
RUN-CLI.cmd privacy
```

也可以直接调用 `python cli.py <子命令>`，加 `--verbose` 查看详细日志，`--json` 获取结构化输出。

#### plan.json 示例

将以下内容保存为 `plan.json`（路径请替换为实际占位值）：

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

`extra_roots` 可列出需要额外扫描依赖引用的目录（如软件自定义配置目录），会在默认配置目录之前优先扫描。GUI 中对应「② 依赖检测 → 额外扫描根目录」，多个路径用分号分隔。

执行迁移与后续维护：

```cmd
RUN-CLI.cmd migrate --plan plan.json
RUN-CLI.cmd verify --plan plan.json
RUN-CLI.cmd resync
RUN-CLI.cmd rollback
RUN-CLI.cmd cleanup
RUN-CLI.cmd cleanup --confirm
```

---

## 安全设计

1. **不删源数据**：迁移阶段采用复制 + 校验，保留源目录与原文件，直到确认新位置完整可用； Junction 策略下原位置仍保留访问入口。
2. **占用预检**：扫描当前运行进程，发现源路径被占用时提示先关闭相关程序，避免复制出不一致的文件。
3. **状态与快照**：迁移前记录 `state.json`，保存路径映射、备份位置与引用修改清单，供后续校验、增量同步与回滚使用。
4. **回滚**：按快照恢复被修改的配置与引用，并还原源位置数据，尽量把系统恢复到迁移前状态。
5. **清理多重护栏**：`cleanup` 默认只做预演；必须显式加 `--confirm`，并核对备份目录存在且状态匹配后才允许清理，降低误删风险。
6. **隐私自检**：发布前运行 `python tools/privacy_check.py`（或 `RUN-CLI.cmd privacy`），检查文档中是否混入真实用户名、邮箱、令牌或本机路径。

---

## 常见问题

**Q：迁移后某个软件提示找不到数据？**
A：先运行 `RUN-CLI.cmd verify --plan plan.json` 核对目标数据；若使用「统一更改引用」策略，请检查该软件是否有未被扫描到的自定义配置路径，必要时补扫额外目录；也可回滚后改用「保留 Junction」策略。

**Q：为什么预检提示目标可用空间不足？**
A：迁移需要容纳完整副本，建议目标盘预留大于源数据体积的空间，并清理临时文件后重试。

**Q：可以只迁移部分子目录吗？**
A：可以。GUI 中多选所需条目，或在 `plan.json` 的 `selections` 中列出对应 `relative` 相对路径。

**Q：迁移需要联网或安装第三方库吗？**
A：不需要。核心、界面与命令行均仅使用 Python 标准库。

**Q：日志和状态文件保存在哪里？**
A：由 `migrate_core.py` 中的 `STATE_DIR`、`STATE_FILE`、`LOG_FILE` 定义，位于用户本地应用数据目录与系统临时目录，不会写入项目源码目录。

---

## 许可证

MIT License，详见 [LICENSE](LICENSE)。Copyright (c) 2026 Hy4flash。

## 致谢

感谢 `gitHowToName/workbuddy-migrate` 项目提供的安全迁移设计思路，尤其是「不删源数据、占用预检、可回滚、备份清理护栏」等实践，本工具在此基础上扩展为通用磁盘内容迁移方案。
