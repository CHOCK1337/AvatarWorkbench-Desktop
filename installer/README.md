# Windows 桌面版

## 首次使用

首页的三张示例图由 Salt 的 VRChat 构建在 Unity 里渲染。点击右侧缩略图切换黑银骑士服、连帽衫和花蕾裙。切换只影响首页展示，不会更改当前工程、安装衣装或上传图片。桌面版只包含展示用的 PNG。

1. 在[独立的桌面版发布页](https://github.com/CHOCK1337/AvatarWorkbench-Desktop/releases/tag/desktop-v2026.12.23)下载 Win64 安装程序和校验文件。安装程序未签名。默认安装三个适配器，也可只选需要的客户端。请将它安装到固定目录，保留原来的 ZIP 和 Unity 工程。
2. 打开工作台，在首页点“选择 Unity 工程”，添加带有 Assets 和 ProjectSettings 的 Unity 工程。选择客户端，点击“预览接入”。请先保存并关闭该工程，核对路径后再点“安装或升级”。首次使用 DSH 时先启动客户端并配置模型。
3. 重开工程，等 SDK 和依赖编译结束，在“工程管理”中点“连接诊断”。如已有旧版 MCP 配置，请先查看预览中的冲突，避免两个安装目录同时写同一工程。
4. 在“改模工作台”导入截图，圈选部位、选择适配方式并填写要求。小窗口会自动收起截图列表，点“缩略图”可切换显示。点击“保存并复制需求”，把复制的内容粘贴到相应客户端。实际改模仍通过原客户端和 Unity 执行。工作台同步反馈和操作权。也可以从素材库选择素体和衣装，点「开始改模」创建工程或选择已有工程。已登录且支持命令行的客户端可选自动发送。
5. 需要手改时点“我来操作”。等待当前写入结束，再改工程。只有在确认客户端已经停写时才用“立即接管”。改完点“交回 AI”，在客户端继续对话。

在首页点“继续改模”回到当前工程。顶部导航可切换八个页面，包含独立的 MochiFitter 库，右侧可关闭界面动效。点击右上角“已选素材”可回到改模工作台。校验安装包、自定义路径和回滚操作位于“工程管理 → 更多设置”。DSH 不提供回滚。

## BOOTH 日报

桌面端优先读取[工作台衣装日报](https://avatar-workbench-daily.balmy-moose-1031.chatgpt.site/)。北京时间每天 10 点起尝试生成新一期，实际期次看右上角的日期。打开最新一期时工作台会检查日期，手动点「刷新」可跳过本地缓存。停留在往期时不会自动切走。

- 零元上新取 BOOTH 标价为零的新品。人气商品按 BOOTH 的人气顺序展示，可能含往期作品。部分免费线索来自标题和检索结果，赠品、试用版和部分配件都可能在内，请以商品页为准。每组最多 60 条。
- 点缩略图切换照片，点主图打开商品页。点「选用」把链接加入改模需求。衣装文件请自行取得并按作者条款使用。
- 当主站不可用或期次落后时，会尝试 [Loliice 原站](https://loliice.github.io/booth-daily/)。往期日期合并两处来源。两处的筛选、排序和翻译不同，备用站有中文字段时可切换中文。如来源都失败，会保留最近成功的本地缓存，并标明离线。感谢 [Loliice / booth-daily](https://github.com/Loliice/booth-daily)。

## 桌面更新

原仓库版本使用旧更新地址，第一次迁移需从本仓库手动下载。先保存工作，关闭工作台、Unity 和相关客户端，安装到原目录。独立桌面版启动时检查本仓库的 desktop-v 正式版。遇到 GitHub API 限流时读取同一仓库的发布订阅。插件 ZIP、预览版和草稿各自独立。可在右上角的更新窗口关闭启动检查，或开启自动下载并校验。保存工程并关闭 Unity 和对应客户端后，点“立即安装并重启”。更新前会再次核对 SHA-256，失败则停止。保留原有接入数据，工程里的插件仍通过“安装或升级”更新。

发布新桌面版时使用独立标签 desktop-vYYYY.MM.DD，同一天再次发布时可追加修订号（如 .1），上传同次构建的 EXE、同名 .sha256 和 update-manifest.json。发布前用本地更新源验证完整升级，勿将本机构建信息、缓存或用户配置作为附件。

## 构建说明

使用 **PySide6-Essentials (Qt 6)** + **PyInstaller (`--onedir`)** 构建纯原生桌面软件 `app\AvatarWorkbench.exe`（零浏览器、零本地 HTTP 端口），再使用 **Inno Setup 6**（本地验证版本 `6.7.1`）将其与 `editions/codex`、`editions/dsh`、`editions/codex/antigravity` 一并打包为 Windows x64 安装程序。

该构建流程**不会修改** `editions/codex/` 或 `editions/dsh/` 下的任何文件，并通过调用现有 `pack.py --full`（以及可选的 `--from-*-zip`）与包内 `verify_package.py --strict` 确保每个载荷文件的 SHA-256 与发行清单逐字节一致。

## 环境要求

- Windows 10/11 x64
- Python 3.14（本次使用 `py -3`）
- 独立桌面构建虚拟环境 `.venv-desktop/`（已 `.gitignore`）：
  ```bat
  py -3 -m venv .venv-desktop
  .venv-desktop\Scripts\python.exe -m pip install PySide6-Essentials==6.12.1 PyInstaller==6.22.3
  ```
- Inno Setup 6（自动探测 `PATH` 与默认安装目录，也可通过 `--iscc` 指定）
- 若从源码构建，需已准备 `editions/codex/runtime` 和 `editions/dsh/runtime`（或使用 `--from-*-zip` 直接传入已校验的 Full ZIP）

## 常用构建命令

默认构建三合一安装器（Codex + DSH + Antigravity 预览版）：

```bat
installer\Build-Installer.cmd --release-date 20261223
```

或直接运行 Python 编排脚本：

```bat
py -3 installer\build_installer.py --target unified --release-date 20261223
```

输出位于 `dist\installer\`：

- `AvatarWorkbench_Setup_20261223_Win64.exe`
- `AvatarWorkbench_Setup_20261223_Win64.exe.sha256`
- `INSTALLER_BUILD_INFO.json`
- `update-manifest.json`（自动更新清单，含强制 SHA-256 与字节大小）

构建单版独立安装器或全部产物：

```bat
py -3 installer\build_installer.py --target codex
py -3 installer\build_installer.py --target dsh
py -3 installer\build_installer.py --target antigravity
py -3 installer\build_installer.py --target all
```

## 常用参数

| 参数 | 说明 | 默认值 |
|---|---|---|
| `--target` | `unified` / `codex` / `dsh` / `antigravity` / `all` | `unified` |
| `--output-dir` | 安装器输出目录 | `dist/installer` |
| `--iscc` | `ISCC.exe` 路径 | 自动探测 |
| `--compression` | Inno Setup 压缩算法 | `lzma2/max` |
| `--release-date` | 发布日期 `YYYYMMDD` | 从 `editions/*/release/PUBLICATION.json` 读取，回退当天日期 |
| `--from-codex-zip` | 从已校验 Codex Full ZIP 暂存 | 无（调用 `pack.py --full`） |
| `--from-dsh-zip` | 从已校验 DSH Full ZIP 暂存 | 无（调用 `pack.py --full`） |
| `--from-antigravity-zip` | 从已校验 Antigravity Full ZIP 暂存 | 无（调用 `pack.py --full --antigravity`） |
| `--keep-staging` | 保留临时暂存目录以便排查 | 否 |
| `--build-desktop-only` | 仅构建原生 PySide6 `AvatarWorkbench.exe`（`--onedir`）到 `--output-dir/app` | 否 |
| `--sign-cmd` | 构建后 Authenticode 签名命令模板（支持 `{exe}` 占位符） | 无（记录 `"signed": false`） |

## 静默安装与卸载示例

三合一安装全部版本：

```bat
AvatarWorkbench_Setup_20261223_Win64.exe /VERYSILENT /SP- /SUPPRESSMSGBOXES /NORESTART /DIR="D:\Tools\AvatarWorkbench" /COMPONENTS="codex,dsh,antigravity" /LOG="install.log"
```

仅安装 Codex：

```bat
AvatarWorkbench_Setup_20261223_Win64.exe /VERYSILENT /SP- /SUPPRESSMSGBOXES /NORESTART /DIR="D:\Tools\AvatarWorkbench" /COMPONENTS="codex" /LOG="install.log"
```

静默卸载（默认保留 `local\` 中的运行配置与回滚备份）：

```bat
"D:\Tools\AvatarWorkbench\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES /NORESTART /LOG="uninstall.log"
```

## 签名挂钩说明

本机默认无 `signtool.exe`，因此未签名构建会在 `INSTALLER_BUILD_INFO.json` 中如实记录 `"signed": false`。在具备证书的环境中，可传入 `--sign-cmd`，脚本会在签名完成后再计算 `.exe.sha256`：

```bat
py -3 installer\build_installer.py --target unified --sign-cmd "signtool.exe sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 {exe}"
```

## 单元测试

```bat
.venv-desktop\Scripts\python.exe -B -m unittest discover -s desktop/tests -p "test_*.py" -v
py -3 -B -m unittest discover -s installer/tests -p "test_*.py" -v
```
