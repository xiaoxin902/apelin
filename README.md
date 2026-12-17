# Apelin 20k 指令补丁：私有 rootless 测试

本仓库只维护自定义指令 20k 源码补丁和私有测试工作流，不包含 AI 人设功能。工作流不发 GitHub Release，也不自动安装。

## 使用

1. 在仓库 **Settings → Secrets and variables → Actions → Variables → Repository variables** 设置：
   - 名称：`APELIN_MACOS_RUNNER`
   - 值：`xcode-27`
   可选设置 `APELIN_XCODE_DEVELOPER_DIR`；不设则使用 runner 当前 Xcode。
2. 在 **Actions → Apelin rootless (private test) → Run workflow** 输入当前最新的正式标签，例如 `v0.4.17`（若已发布更新版本，则填新版）。
3. 工作流只构建最新稳定版，且必须有同版本的 `apelin-X.Y.Z-instructions-20k.patch`。缺少补丁时会报告并停止，不回退到旧版或旧补丁。补丁无法干净应用、测试失败或打包失败时直接报错，不自动改源码或跳过测试。
4. 成功后从该次运行的 **Artifacts** 下载 rootless 测试 `.deb`、`SHA256SUMS`、构建信息，以及构建生成时的 dSYM。测试包沿用官方包标识符和版本，不能与正式版并装。

定时任务每天分页检查从 `v0.4.10` 起发布的稳定 `vX.Y.Z` Releases，不只读取 `latest`。已有同一提交、补丁、工作流配置且尚未过期的 Artifact 时跳过昂贵构建；手动运行会重建。Artifacts 请求保留 30 天，受仓库策略限制，过期或删除后定时任务会重建。

离线规划测试：`python3 -B -m unittest ci.test_plan`。在官方 v0.4.10 固定提交的干净源码目录上，可运行 `python3 -B ci/check_patch_chain.py <源码目录>` 检查补丁精确上下文、回滚和字符串目录。完整 Swift 测试与 rootless 构建仍需兼容的 Apple Silicon macOS、Xcode 和 SDK。
