# 今日老婆

<img src="https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_wife/main/logo.png" width="96" alt="今日老婆">

群聊每日老婆插件：每天随机抽取一位群友做伴侣，可以许愿、强娶、锁定和分手，结果以卡片图片展示，附管理页面

![卡片示例](https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_wife/main/assets/preview-card.jpg)

## 安装

在 AstrBot 插件市场安装，或把仓库放到 `data/plugins/astrbot_plugin_wife` 后重载插件。需要 AstrBot 4.30 或更高版本。

插件直接使用 AstrBot 已有的连接，装好就能用，不需要填写地址或 Token。

## 支持的平台

能抽到哪些人，取决于平台给不给成员名单：

| 平台 | 能抽到的人 |
| --- | --- |
| QQ（OneBot v11，SnowLuma、LLBot 等协议端） | 全部群成员 |
| Discord、Slack、KOOK、Mattermost、飞书、Satori、Misskey、LINE | 频道或群里的全部成员；没有读取成员的权限时，只有说过话的人 |
| Telegram、QQ 官方机器人、钉钉、企业微信智能机器人 | 最近 30 天在群里说过话的人 |

- 只能看到 @ 自己的消息的机器人，也就只认识 @ 过它的人。Telegram 可以在 BotFather 里关闭 Group Privacy，让它看到全部消息。
- LINE 发图片需要在 AstrBot 里设置 https 的「对外可达的回调接口地址」，没有设置时发文字。
- 企业微信应用、微信公众号、个人微信和 WebChat 只有私聊，不能使用。
- QQ（OneBot v11）以外的平台会记录说话人的用户 ID、昵称和头像链接，30 天没说话就删除，不保存消息内容。

## 指令

| 指令 | 说明 |
| --- | --- |
| `/今日老婆` | 随机抽取一位群友作为今天的伴侣，已经配对时显示当前伴侣 |
| `/查询老婆` | 查看今天的伴侣和状态：普通配对、许愿或强娶，是否已锁定 |
| `/我要分手` | 和当前伴侣分开，双方进入冷静期 |
| `/今日CP` | 查看本群今天所有的配对，以及每对是普通配对、许愿还是强娶，是否已锁定 |
| `/许愿 <@群友\|用户ID>` | 指定一位还没有伴侣的群友，成功才扣次数 |
| `/强娶 <@群友\|用户ID>` | 抢走别人的伴侣，成功与否都扣次数 |
| `/锁定` | 锁住当前关系，今天不会被别人强娶 |
| `/老婆帮助` | 查看玩法、指令和当前规则（别名 `/老婆菜单`） |

- 用户 ID 在 QQ 上就是 QQ 号，卡片上昵称下面显示的就是。其他平台也可以写用户名或昵称。
- 配对是双向的，被抽到的人也算有了伴侣。每个群分开计算，零点后重新开始。
- 自己有伴侣时不能许愿或强娶，要先分手。
- 强娶没有伴侣、已锁定、在冷静期或在黑名单里的群友都会失败，并扣一次次数。写错对象、冷却时间没到时不扣。
- 锁定只防别人强娶，双方都可以锁定，也仍然可以分手。
- 分手次数用完后再分手会被拒绝，并暂停使用配对玩法一段时间。
- 零点按 AstrBot 设置的时区计算。

## 管理页面

在插件详情页打开「今日老婆管理」：

![管理页面](https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_wife/main/assets/preview-dashboard.jpg)

- **总览**：今天的配对、许愿、强娶、分手和冷静期数量，以及各群的情况。
- **配对列表**：查看各群今天和以前的配对，可以按群、日期筛选，或搜索昵称、用户 ID 和群号。
- **黑名单**：对所有群或单个群屏蔽某个 QQ 号或用户 ID。
- **数据重置**：对单个群或所有群，清空今日配对、互动次数、冷静期、分手记录或往日配对。

## 插件配置

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| **配对与分手规则** | | `pairing` |
| `max_daily_breakups` | `3` | 每人每天最多分手几次，`0` 为不限制 |
| `breakup_block_hours` | `24` | 超限后暂停使用配对玩法多少小时，`0` 为只拒绝分手 |
| `cooling_hours` | `48` | 分手后多少小时内两个人不会再配到一起，`0` 为没有冷静期 |
| **互动次数** | | `interaction` |
| `daily_wishes` | `1` | 每人每天许愿几次，`0` 为不限制 |
| `daily_robs` | `2` | 每人每天强娶几次，`0` 为不限制 |
| `daily_locks` | `1` | 每人每天锁定几次，`0` 为不限制 |
| `rob_cooldown_seconds` | `30` | 同一个人两次强娶之间要隔多少秒，`0` 为不用等 |
| **卡片与显示** | | `display` |
| `use_card` | `true` | 结果做成卡片图片；关闭后发文字和对方头像 |
| `show_avatar` | `true` | 显示头像；关闭后卡片上用昵称的第一个字代替 |
| `name_max_length` | `10` | 昵称最多显示几个字 |
| **隐私屏蔽** | | `privacy` |
| `blacklist` | 空 | 黑名单。填 `用户ID` 对所有群生效，填 `群号:用户ID` 只对一个群生效 |

- 黑名单里的人不会被抽到、许愿或强娶，也不能自己抽。配置页和管理页面的名单同时有效。
- QQ 以外的群号要写成 `平台ID:群号`，在管理页面的总览里能看到，例如 `telegram:-100123:456`。
- QQ 群管家、QQ 官方机器人和机器人自己始终不参与，不用填。
- 数据保存在 `data/plugin_data/astrbot_plugin_wife/wife.db`，更新插件不会丢失。

## 交流与反馈

使用问题、Bug 反馈和功能建议欢迎加群交流：

<table>
  <thead>
    <tr><th>吟枢苑✨吟窝（插件反馈群）</th></tr>
  </thead>
  <tbody>
    <tr><td align="center">群号：1059351824</td></tr>
    <tr><td align="center"><img src="https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_wife/main/assets/qq-group-chat.jpg" width="320" alt="吟枢苑插件反馈群二维码"></td></tr>
  </tbody>
</table>

## 参考与许可

玩法灵感来自 [jmt059/DailyWife](https://github.com/jmt059/DailyWife)，感谢原作者；本插件独立重写。字体等第三方内容见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。以 [AGPL-3.0](LICENSE) 许可发布。
