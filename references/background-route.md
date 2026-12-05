# 临时只做后台文字，不占用前台

当已有绑定获准前置研究窗口，而用户后来要求保留前台给其他工作时，单独开启 `text-mode background` 不会撤销原前台路由。使用下面的收窄入口：

```sh
python3 scripts/xhs_background_route.py --project "/path/to/project" --binding "existing-binding" --reason "本轮仅后台文字读取，前台留给其他任务"
```

它在原项目锁和账号 lease 下，只把该绑定的 `foreground_window_roles` 设为空列表、`background_text_collection` 设为 `true`。保留原应用前置授权文字、账号与标签、导航回执、采集和审读进度及全部 STOP。变化意图、原绑定和核验结果写到仓库外该项目的 `bridge/background-routes/`；不发浏览器命令，不选择、导航或前置窗口，也不自动恢复前台路由。

原访问 STOP 继续阻断；本地保存或核验失败会返回失败，不能据此声称模式已切换。若保存结果不明，先检查原绑定和私有回执，不自动回退整份旧绑定。

后续调用仍需沿用选定绑定并明确文字模式。不要额外调用应用前置、窗口恢复或可见性准备。图片、视频和公开留言继续保留待办；后台文字可读不代表这些操作可用。此入口不协调其他工具直接控制原生 Chrome 的行为，也不承诺平台分页或渲染一定成功。
