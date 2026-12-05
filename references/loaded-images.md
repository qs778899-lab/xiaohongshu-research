# 后台读取已加载图片

原评论只有图片占位而没有实际地址时，先用同一入口 `--kind comment --comment-id 实际CID --inspect-only`。只读该已观察评论的 img 地址、类名与解码状态，区分表情、头像和真实附件；此时不要求 `--image-url`，不返回像素，也不作已阅证明。清单不足以单独证明不存在折叠附件。

用户要求后台核查、不占用另一任务前台时，可以用 `scripts/xhs_loaded_image.py` 读取原自有详情标签中**已经解码**的一个确切图片。此入口创建不插入页面的 canvas，仅复制现有像素；不 fetch、下载新地址、改变样式、滚动、选择图片、激活标签或前置窗口。原截图、轮播和评论查看器仍沿用各自的前台保护。

```sh
python3 scripts/xhs_loaded_image.py --project "/研究项目" --binding "原绑定" --source "/研究项目/body.json" --image-url "原文中已观察的完整图片URL"
python3 scripts/xhs_loaded_image.py --project "/研究项目" --binding "原绑定" --source "/研究项目/comments.json" --image-url "原文中已观察的完整图片URL" --kind comment --comment-id "实际CID"
```

必须先从当前页面保存正文或评论快照。来源位于原项目、同账号，图片完整 URL 出现在其 `media[].url` 或指定 CID 的 `images` 中；不由图片 ID 拼地址。角色必须自有、明确后台且前台角色列表为空，使用原账号 lease、STOP、PAUSE、目标归属和现有连接。旧 STOP 仍按原网页授权核验，不恢复 API 或媒体下载通道。

入口核对精确原帖、当前账号、原 lease target、图片 URL、解码尺寸及复制前后的 DOM 资源。重复节点仅当地址和自然尺寸一致时可取一张，不按节点数计算图片。评论需真实 CID 唯一定位。只读原窗口状态前后相同才接受结果；canvas 跨域限制、未解码、源变化、未知目标、像素预算或访问提示都停止，不用其他地址或前台截图自动补救。

PNG 和来源侧车保存在项目 `bridge/loaded-images/`，记录像素哈希、来源哈希、尺寸、document 可见性和原窗口状态。读取成功仍为 `visualReviewPerformed=false`；Codex 必须实际查看图片后另写语义审读回执。以保存尺寸判断文字是否足够清晰，模糊名字保留不确定性。图片像素可能是网页加载的缩略版本，不能称原始分辨率。

`renderedInventory` 是当前 DOM 可见的图片地址、轮播计数、video 元素和附件地址观察。它不证明未加载、折叠、删除内容不存在，不能单独完成轮播、整楼附件或视频范围。读取一个完整解码图片可以解决该项名字或上下文缺口，不能代替逐层覆盖；与旧截图复用时保留不同采集日期和来源。

验证使用拦截所有 HTTP 的合成页面，覆盖已加载像素、原址/帖子不符、稳定 CID、重复节点、账号守卫和其他标签内容不变。真实后台像素可读与前台焦点未变另外按每次侧车核对。
