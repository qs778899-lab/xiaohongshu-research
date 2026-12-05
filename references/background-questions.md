# 已授权的后台姓名问询

仅当用户明确要求向原帖作者询问医生姓名时使用。默认检索仍只读。该入口操作已有、自有、固定账号的后台详情标签，不导航、不选择或前置窗口、不使用系统鼠标键盘、不调用站点发布 API。不要扩展为营销、私信、批量催问或无人审读的自动回复。

## 先审读，再发送

沿用原项目账号 lease、STOP、PAUSE 和目标归属。绑定必须已有 `foreground_window_roles=[]`、`background_text_collection=true`；需要切换时使用已授权的[后台路由收窄](background-route.md)，发送器不改授权或恢复旧窗口路由。先读取正文、完整一级评论和楼中楼，审读相关图片、同作者相关帖子及历史问询。确认机构、医生仍未明确、作者未拒绝透露，且没有其他人已提出相同问题。缺少配图或楼层时保留待查，不为发送而伪标完整。

只支持向原帖作者发一级评论。目标是独立评论者、当前处于回复模式或有用户草稿时停止，不改目标、不删除草稿、不取消回复。另一个任务需要前台时，未读图片继续作为缺口。

## 外部意图与回执

材料都存于仓库外的原项目。意图 JSON 包含：

- `comment_kind="top_level"`、`purpose="doctor_identity"`。
- `account_uid / recipient_uid / note_id / context_id / page`：已核对的原账号、作者及详情标签；`page` 是 CDP target ID，不是当前活动标签。
- `message`：已审读的礼貌短问句，最多 300 字、单行。`root_comment_id / recipient_comment_id` 留空。

回执包含同一 `account_uid / recipient_uid / note_id / message`、`reader="codex"`、`reviewed=true`、带时区的 `reviewed_at`、实际审读 `summary` 和既有用户授权 `authorization`。以下布尔值必须来自实际核查：`doctor_still_unknown / institution_confirmed / all_comments_fully_read / fresh_page_loaded / relevant_media_reviewed / related_author_records_reviewed / existing_inquiries_reviewed / no_duplicate_question / no_declined_identity_request`。

`body_sources / comment_sources / context_sources / inquiry_history_sources` 均为非空 `file / sha256` 数组，文件在原项目内。前两组另含真实 `observed_at`，要求最近 15 分钟的同账号、同帖正文和完整评论快照；评论沿用[发布复核](public-comment-verification.md)的 END、父楼及回复完整标准。旧来源不能靠改回执时间冒充新读取。来源和布尔校验不能代替语义审读。

历史问询源使用 `format="background-question-history-v1" / account_uid / attempts`。每个旧尝试含 `note_id / recipient_uid / state / source`，状态为 `attempted / visible_confirmed / unknown`，来源为实际旧尝试的 `file / sha256`。纳入该账号各旧项目已有发送及不确定尝试；复制来源时保留哈希和出处。无旧尝试可显式空列表，不得遗漏旧工具或手工发送。同帖或同作者旧尝试阻止新发送。未发送草稿不伪装成尝试。

## 运行

先只读检查当前表单，不填字、不发送、不消耗发送名额：

```sh
python3 scripts/xhs_background_question.py --project "/研究项目" --binding "原绑定" --intent "/研究项目/intent.json" --probe
```

完成审读后单次提交：

```sh
python3 scripts/xhs_background_question.py --project "/研究项目" --binding "原绑定" --intent "/研究项目/intent.json" --review "/研究项目/review.json"
```

入口先读原 lease，再核同账号、URL、作者、文档时间、唯一一级评论框。填字使用目标页面自己的 `input` 事件，提交只点击该表单的“发送”，不调用 `focus()`。填字和点击分别核对目标与文档；填写标记和完整文案必须相同。每步前后只读原窗口状态，变化即停止，不抢回焦点。没有任意脚本、任意选择器或前台兜底。

## 去重、异常与后续

发送前在共享账号目录建立不可覆盖的尝试记录，按账号、原作者及询问目的去重，不以文案、帖子、项目或 binding 的改变重新取得名额。同作者另一段独立经历也先人工核对，不自动追问。不同作者至少间隔三分钟；到期只代表可以重新评估下一条，不自动发送。填写、点击前后未知结果及崩溃都保留已消耗尝试，不能重试或删除记录。

项目 `bridge/background-questions/` 保存探针、意图、回执、填写、单次提交及失败原因。`submitAttempted=true` 不等于发布成功。随后用原采集器重新读原帖，交给 `xhs_public_comment_check.py` 核对真实 CID、本人 UID、完整文案及作者，再检查回复。当前未见或完整复核未见都不允许自动补发。

验证、登录墙、访问限制进入原 STOP，保留原标签供用户验证。入口不清理旧 STOP、不恢复受限 API、不换账号或 binding 绕过。其他故障保留草稿和断点，不调用前台窗口恢复器。

## 验证边界

合成浏览器测试核验页面内填写、一次点击、草稿、回复模式、身份与文档变化、验证码中止及另一标签内容保持。实地只读探针可验证表单、隐藏状态和原窗口焦点前后未变，但不能证明平台接受了真实留言。真实提交需逐次复核；不能把代码发布、离线测试或表单可读写成所有账号均已实测可用。
