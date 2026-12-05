# 一级评论与回复的离线发布复核

`scripts/xhs_public_comment_check.py --intent I --review R --output O` 只核对已经尝试发送的公开评论；不联网、不发送、不修改台账，也不恢复补发资格。输出必须保存在仓库外的新文件。它不能证明其他账号可见或投递失败。

意图必须显式选择 `comment_kind=top_level` 或 `comment_kind=reply`。`reply` 直接使用原有 [回复核验规则](public-reply-verification.md)，不放宽父楼与被回复评论校验；原入口仍可使用。

一级评论意图包含 `note_id / recipient_uid / account_uid / message / submitted_at`，`root_comment_id / recipient_comment_id` 留空。`recipient_uid` 是原帖作者，不是某条评论作者。不要为通过旧接口虚构父楼 CID。

一级评论阅读回执包含：

- `comment_kind=top_level / reader=codex / reviewed=true / account_verified=true / account_uid / note_id / reviewed_at / summary`。
- `observations`：发送后的实际原帖评论快照。
- `author_observations`：发送后实际读取的原帖正文快照，沿用 `stage=body`、`authors[].url`。重复的同一作者链接允许存在，但所有链接必须能唯一对应意图中的原帖作者 UID。

两个来源数组均使用 `file / sha256 / observed_at`；文件是绝对路径的实际 JSON，日期带时区。核对来源哈希、发送后时间、原帖 URL、回执阅读时间与来源中存在的当前账号 UID。没有这些来源时保留核验缺口，不能用昵称、旧截图或手写作者字段代替。

只有当前评论快照出现本人公开 UID、实际稳定 CID、完整文案、`is_reply=false`，且没有父楼及直接回复关系，才得到 `visible_confirmed`。正文来源同时核对目标原作者。可见性确认不要求其他楼已全部读完；完整性不足仍须保留其他楼的未读任务。

`not_visible_after_complete_check` 需要实际新加载原帖、完整读完当前评论，并在回执声明 `fresh_page_loaded=true / all_comments_fully_read=true`。来源还必须有明确 END、完成的一级分页、无剩余楼、所有已观察父楼与完整楼层对应、正文及 UID 齐全、无折叠或缺失回复。空评论需实际空组件的 `acceptedAsEnd=true / loading=false`。未读范围、布尔值代替数组、未读楼或仅有总数不提升为“完整复核后未见”。

原始意图和发送事件分别保存时，可在仓库外创建派生核验意图，显式补充类型与实际单次点击时间，保留原记录及来源映射。核对器只检验材料一致性，不能替代实际阅读，也不据此推断已收到答复。
