# Avatar Workbench Desktop · VRChat 改模工作台

在 Windows 桌面上看衣装、管理 Unity 工程、圈出想改的部位，按工程选择 Codex、DSH 或 Antigravity。实际试穿和修改在 Unity 中完成。

**[下载 Windows x64 安装包 v2026.12.20.4](https://github.com/CHOCK1337/AvatarWorkbench-Desktop/releases/download/desktop-v2026.12.20.4/AvatarWorkbench_Setup_20261220.4_Win64.exe)**　[发布说明和 SHA-256](https://github.com/CHOCK1337/AvatarWorkbench-Desktop/releases/tag/desktop-v2026.12.20.4)　[浏览衣装日报](https://avatar-workbench-daily.balmy-moose-1031.chatgpt.site/)　[安装与构建](installer/README.md)

**从原仓库迁移**　旧桌面版仍检查原仓库。保存工作并关闭工作台、Unity 和相关客户端，手动下载一次新版，安装到原目录。此后点「检查更新」即可从本仓库升级。[独立插件和旧版下载](https://github.com/CHOCK1337/vrchat-avatar-acceptance-workflow/releases)继续保留。

## 桌面版能做什么

- **先看衣装。** 无需打开 Unity 就能按日期浏览 BOOTH 公开商品，切换商品图，点「选用」把链接带入改模需求。原始文件需自行取得。工作台优先读取云端日报，期次落后或不可用时尝试 [Loliice 的日报](https://github.com/Loliice/booth-daily)，离线保留缓存。
- **圈出问题。** 在截图上标出袖口、鞋头等部位，说明要修改什么、保留什么。点「保存并复制需求」，粘贴到所选客户端的会话后发送。修复了从素材库送去圈选时生成重复草稿的问题。
- **随时接手。** 点「我来操作」，等到「你正在操作」再手动调整。保存后点「交回 AI」，回到原会话继续。首页可点击缩略图切换 Salt 的三套 Unity 实拍，不会变更工程。

## 从素材开始改模（桌面版 2026.12.21.3 起）

1. 在首页或工程管理中点「新建工程」，也可以先在素材库把一个素体和所需衣装加入需求，点「开始改模」。同款有多个适配版本时，请选中实际要用的文件。BOOTH 商品链接仅作参考。
2. 选用已有工程，或指定存放位置和新工程名。新工程使用本机 Creator Companion 的 Avatar 模板、对应版本的 SDK 缓存和可选依赖。首次使用如缺少缓存，请先在 VCC 中建一个 Avatar 工程并完成依赖下载。
3. 选择已安装的客户端，确认自动优化和发送选项。首次接入前请保存并关闭目标 Unity 工程。DSH 会备份并接入选中的配置，请先退出 DSH。点击启动后会核对工程、工作台、MCP 和 Unity 编译状态，可停止等待或只保存需求。没有选择素材时只准备工程。
4. 勾选自动发送后，Codex CLI、Antigravity CLI 或已配置的 DSH headless 可以在工程目录启动新会话，使用该客户端已有的模型、权限和额度。DSH 桌面版需要在打开的客户端粘贴发送。缺少命令行工具时可从改模工作台复制交接文本。请以收件箱中的实际回复为准。

自动优化由客户端在装配后按工作流执行，保留原贴图、表情和菜单。生成计划不会修改原素材，不会自动上传或启动游戏。人工接管期间不会发起新的自动改模。

## 中断后继续改模（桌面版 2026.12.21.5 起）

在「改模工作台 → 反馈收件箱」顶部点「继续」，核对素体、素材数量、任务编号和工程后确认。选择 Antigravity，在没有新素材或圈选时单独发送「继续」也会打开这个入口。存在多个待恢复的装配任务时先选择一条，单独的补充说明不会取代原衣装任务。

工作台会打开原 Unity 工程，最多等待 8 分钟完成编译和连接检查。托管任务在本机保存会话编号与原始输入摘要。重开工作台后通过 ACP 加载原会话，核对历史中的工程和需求编号，读取最新进度再继续。原授权不会重放。素材变更、需求已过期或仍有人操作时会停止。手动修改完请先点「交回 AI」。

如果旧版没有保存会话编号，可用原需求启动新会话。加载失败时不会自动新建会话或重复发送。确认原会话已经停止后，可以在确认框选择「改用新会话」。工作台要求先检查当前候选和已完成步骤，不能恢复 Unity 中从未保存的场景改动。

## Antigravity 无人值守（桌面版 2026.12.21.4 起）

在「开始改模」里选 Antigravity，保留「无人值守」和自动发送，点「启动并发送」。已保存且尚未读取的任务，也可在「改模工作台 → 反馈收件箱」核对素体、素材数和编号后点「托管运行」。先确认原窗口已停止处理该条需求，避免重复发送。运行时可最小化工作台，关闭工作台会停止托管。

工作台通过本机 [agy ACP](https://antigravity.google/docs/ide/extensions/acp/) 启动单次任务，核对工程、素材版本和 Unity 实例，向会话指定本工程的两个 MCP 服务。使用客户端原有账号和额度。会话优先使用可用的 Auto 模式，其次选择 Accept edits，允许工程内编辑。缺少终端沙箱时仍可能需要确认命令。取消勾选可回到交互终端。

- 在「Unity 操作权」看运行时间和最新步骤。「记录」只在本轮保留工具状态和最近回复。收件箱中的 AI 回执用于核对结果。
- 对客户端仍请求授权的操作，工作台只自动单次放行能精确匹配的插件说明、所选文件读取及当前工程和需求的只读查询。不会根据窗口文字自动按回车，也不写永久许可。
- 其他操作点「审阅」查看内容、仅允许一次或跳过。90 秒未处理会跳过，没有单次拒绝选项则取消。累计跳过 3 次、Antigravity 连接超过 2 分钟、连续 10 分钟没有进展或总计 2 小时，托管会停止。需要登录、选择目标或补充信息时查看记录与收件箱。
- 点「停止」取消本轮，点「我来操作」同时申请人工接管。等到显示「你正在操作」再改 Unity。保存后点「交回 AI」，按实际进度发起复查，工作台不会自动重发旧需求。

## 首次接入

选择 Unity 工程和客户端，预览接入，保存并关闭目标工程后确认安装。重开 Unity 等待编译，再在工程管理中运行连接诊断。需要自行准备 Unity、VRChat SDK、客户端、模型和素材。Antigravity 仍为预览版。

安装包未签名，包含受非商业许可约束的 UnityMCP-VRC，详见[第三方说明](THIRD_PARTY_NOTICES.md)。代码沿用[原工作台仓库](https://github.com/CHOCK1337/vrchat-avatar-acceptance-workflow)及其装配和验收规则。本仓库独立维护 Windows 桌面版。

### 各客户端独立 ZIP

按你正在用的客户端选一行。打开 Release，下载附件里的 **Full ZIP** 和同名 `.sha256`。GitHub 自动生成的 Source code 包不含便携运行环境。

| 使用宿主 | 安装说明 | 完整安装包 |
|---|---|---|
| Codex | [开始使用](editions/codex/START_HERE.md) | [Codex v0.1.9](https://github.com/CHOCK1337/vrchat-avatar-acceptance-workflow/releases/tag/codex-v0.1.9) |
| DeepSeek Harness（DSH） | [开始使用](editions/dsh/START_HERE.md) | [DSH v0.3.8](https://github.com/CHOCK1337/vrchat-avatar-acceptance-workflow/releases/tag/dsh-v0.3.8) |
| Google Antigravity | [本机工作区接入](editions/codex/antigravity/START_HERE.md) | [Antigravity v0.1.0-preview.5 · 预览版](https://github.com/CHOCK1337/vrchat-avatar-acceptance-workflow/releases/tag/antigravity-v0.1.0-preview.5) |

完整解压到新的固定目录，先运行 `Verify-Package.cmd`。保存并关闭目标 Unity 工程，运行 `Setup.cmd`，再重开工程并按包内说明运行 `Doctor.cmd`。旧版用户请先看[升级说明](editions/README.md#upgrade)。

## Unity 插件的装配和验收功能

- **跨本体穿衣。** 有作者提供的目标版时优先使用。两端有匹配的 Profile 时可以接入 MochiFitter，自行选择这次转换的 Prefab。没有 Profile 也可以用源衣装和两侧身体网格制作候选，随时另存副本继续手调。
- **检查穿上和脱下的效果。** 在构建后的候选上切两轮换装菜单，换姿势检查袖口、鞋头和衣片。对照形态键联动和 PhysBone 表现，定位需要手修的部位。
- **更新衣装时保留修正。** 在预览中调袖口、改颜色，按目标保存。提交前对照旧图和候选图，查看哪些变化来自源衣、哪些修正会保留。绑定冲突可以定位或丢弃候选，保留上次的有效结果。
- **手动接手。** 在等待官方转换时点「停止等待，转到手动适配」，可以把已选素材带到手动窗口。日常改模时点「我来操作」，改完后交回复查。

Unity 中打开 **Tools → Avatar Workbench → 作者工具**。详见[作者工具手册](editions/codex/docs/AUTHOR_TOOLS.md)、[跨本体操作步骤](editions/codex/skills/assemble-vrchat-avatar/references/cross-body-fit.md)和[三版接入与验证](editions/README.md)。

完整包提供工作台、两个 MCP、便携 Python 和 Node。客户端、Unity、VRChat SDK、模型、衣装与适配插件由用户准备。随附 UnityMCP-VRC 受 **CC BY-NC 4.0 非商业许可**约束，请阅读包内第三方许可。

## 独立验收工作流

下面是仓库根目录的严格验收规范与命令行工具（`0.3.0-rc1`）。日常改模使用上方工作台及相应宿主的 Skill。

## 解决的问题

- 在导入前一次性预检全部衣服、插件、依赖、菜单入口和性能影响。
- 对覆盖胸部的衣服强制检查 `small / default / large` 三种状态；缺少可信适配证据时直接拒绝进入安装。
- 默认优先复用作者/插件自带的部件菜单，避免根菜单堆满衣服按钮或出现平行的重复菜单树。
- 所有合格部件安装完成后，再做一次统一的视觉、姿势、菜单、行为、尺寸和性能验收。
- 区分静态检查、Unity 已解析状态、NDMF 构建、SDK 构建、VRChat 客户端实测和远端上传，避免把低层级证据误报成最终完成。
- 在不破坏作者源文件的前提下，把纹理、材质槽、未使用对象和平台预算纳入性能优化。
- 对锯齿/毛刺、爆炸网格、穿模、部件残留、错误鞋型/脚型和衣服切换回退进行明确的失败判定。

## 仓库内容

- [`WORKFLOW.md`](WORKFLOW.md)：完整执行规范和状态机。
- [`references/workflow.md`](references/workflow.md)：任务数据、阶段和统一批量验收规则。
- [`references/clothing.md`](references/clothing.md)：根目录严格验收流程的原生衣服和 MochiFitter Profile 准入规则。
- [`references/menu-planning-and-localization.md`](references/menu-planning-and-localization.md)：菜单层级、部件菜单优先和本地化规则。
- [`references/performance-optimization.md`](references/performance-optimization.md)：PC / Android 分平台性能契约和优化边界。
- [`references/acceptance.md`](references/acceptance.md)：视觉证据、穿模和最终验收标准。
- [`scripts/workflow.py`](scripts/workflow.py)：对已记录证据进行 fail-closed 判定的命令行工具。
- [`templates/AssemblyTask.example.json`](templates/AssemblyTask.example.json)：任务记录模板。

## 推荐执行顺序

1. 用五问启动卡一次性冻结：可视化方式、体积限制、内容/胸部/性能目标、菜单结构、交付与上传权限。
2. 只读盘点 Unity 工程、Avatar、平台、SDK、全部候选衣服和插件。
3. 对所有资源统一做预检；不合格资源先拒绝，不导入后再碰运气。
4. 依次安装已通过预检的资源，每件只做灾难性冒烟检查。
5. 冻结一个精确候选版本，统一测试全部衣服、部件、胸部状态、姿势、菜单回退、尺寸和性能。
6. 发现问题时回到最后一个已接受候选，只修复可见缺陷；同一方法两次无改善就切换方法。
7. 分层记录本地验收、SDK 构建、客户端实测和上传结果；任何一层都不能替代下一层。

详细规则见 [`WORKFLOW.md`](WORKFLOW.md)。

## 本地验证

需要 Python 3.10+，不依赖第三方 Python 包。

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -m unittest discover -s scripts/tests -p 'test_*.py' -v
python scripts/workflow.py -h
```

判定工具只验证记录结构和证据闭包，不会修改 Unity、不会调用模型、不会联网，也不会自动给出视觉 `PASS`。最终画面仍需由实际观察者在精确候选版本上验收。

## 数据与版权边界

仓库不包含用户的模型、衣服、纹理、截图、视频、Unity 工程、账号凭据或付费素材。作者源文件应保持只读；修改只落到任务生成的副本或明确的 revision 中。

第三方设计来源和许可见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。核心工作流与本项目自有代码采用 MIT License；`editions/` 中随附第三方组件保留各自许可，完整工作台分发包须遵守对应非商业等条件。
