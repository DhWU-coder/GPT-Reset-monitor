# Codex Reset Monitor

在本机跟踪 [Tibo 的 X 动态](https://x.com/thsottiaux) 和个人 Codex 额度。界面使用北京时间，默认地址为 [http://127.0.0.1:8765](http://127.0.0.1:8765)。关闭浏览器后服务继续运行。

## 安装

建议使用 macOS、Python 3.11 及以上、Node.js 22.12 及以上和 npm。默认使用已通过 ChatGPT 登录的 Codex CLI，需要支持 `codex exec --output-schema` 和 `codex app-server --stdio`。可以在设置中改用 Responses API 或关闭模型和个人额度读取。

```bash
# 在仓库根目录安装并启动
./install.sh
codex-reset-monitor start
```

安装脚本复用或创建 .venv，安装 Python 包、构建前端，并在 ~/.local/bin 中创建命令链接。该目录需要在 PATH 中，也可以直接使用 .venv/bin/codex-reset-monitor。更新代码后重新安装并执行 restart。

## 管理后台

```bash
# 在任意目录运行，重复启动会显示现有进程
codex-reset-monitor start
codex-reset-monitor status
codex-reset-monitor stop
codex-reset-monitor restart

# 修改端口后，后续启动会沿用新端口
codex-reset-monitor restart --port 8877
```

服务只监听 127.0.0.1。进程通过文件锁和健康检查核验身份，端口占用时会提示更换端口。机器休眠时暂停检查，重启电脑后需重新执行 start。日志和数据库位于 ~/.codex-reset-monitor/ 下的 monitor.log 和 monitor.sqlite3。可设置 RESET_MONITOR_HOME 使用独立数据目录，同一实例的管理命令需要使用相同目录。

## 历史帖子和日志

「监控设置」里的「历史帖子保留天数」默认为 **30 天**，填 **0** 永久保留。每天北京时间 03:00 按发帖时间清理过期帖子和分析结果，错过的任务在启动时补跑。缩短保留期会在下次清理时生效。已删除的帖子不会因调长保留期自动恢复，仍可以通过原帖链接手动导入。

清理前会单独保留从已核验帖子识别出的重置和重置卡记录，重置历史、日历与统计不受清理影响。数据库优先复用空闲页，空闲空间达到 1 MB 且占比达到四分之一时，最多每周整理一次。

后台运行时，`monitor.log` 每约 2 MB 自动轮转，最多保留 3 份备份，连同当前日志约 8 MB。设置底部显示帖子总数、数据库占用（含 SQLite 辅助文件）、日志总大小和上次清理时间。

## 检查间隔、缓存与重试

三个周期可在「监控设置」分别调整。单位为分钟，支持小数，保存时四舍五入到整秒。

| 来源 | 默认周期 | 可设范围 |
|---|---:|---:|
| [Tibo 动态](https://codex-reset.com/developers/) | 1 分钟 | 1 至 60 分钟 |
| [NextReset 重置历史](https://nextreset.org/zh/developers/) | 10 分钟 | 5 至 60 分钟 |
| 个人 Codex 额度 | 5 分钟 | 1 至 60 分钟 |

旧版默认的 2 分钟自动迁移到上表配置。旧版自定义间隔或已启用付费 X API 的原有间隔会保留为 Tibo 动态周期。可选的 X API 与免费时间线共用这一周期，分别计算请求时间和重试时间。关闭个人额度读取后不再调度该项。

每个来源独立保存最近一次请求时间和成功结果。手动刷新只请求已到期且没有进行中请求的来源。其余来源沿用本机缓存，重启后仍遵守检查间隔。修改间隔后，下次检查时间从上次实际请求起重新计算。

某个来源失败时，面板保留最近的成功数据。首次失败等待两个周期，连续失败时等待时间逐次翻倍，最长 6 小时。若服务端的 `Retry-After` 指定更晚时间，则按其要求等待。成功后恢复正常周期。可在首页「监控状态」查看下次检查或重试时间。

## 监控方式

- 采集端合并 [Codex Reset 时间线](https://codex-reset.com/api/feed) 的主帖、回复、上下文，通过 [X oEmbed](https://docs.x.com/x-for-websites/oembed-api) 按需核对原帖。已核验的帖子按 ID 复用。长帖的嵌入版本可能被截断，前缀匹配时保留时间线中的较长版本。公开来源有延迟和漏报风险。
- [NextReset 开放数据](https://nextreset.org/developers/) 提供历史事件和补充证据。日历按公告或确认时间标记，重置卡单独统计。未被历史源收录的新公告可能来自模型判断。历史间隔仅供参考。
- 「分析帖子」支持粘贴 Tibo 的单帖链接，例如 [新年重置公告](https://x.com/thsottiaux/status/2138805081932001443)。只请求固定的 X 接口，并核对作者。已分析过的相同内容复用结果。
- 选择「本机 Codex CLI」后，点击「Codex 模型」可查看当前账号的可选模型。输入文字可以筛选，也可以直接保存列表外的模型名。清空或选择「使用 CLI 默认模型」会跟随 CLI 的默认值。模型列表读取失败时仍可手动输入。
- 选择「OpenAI Responses API」后，先填写 API 地址和密钥，再展开「API 模型」。面板通过该地址下的 `GET /models` 加载候选项，支持搜索或手填模型名。修改地址或密钥后，下次展开会重新查询。原地址可沿用已保存的密钥。列表加载失败仍可手填保存，所选模型需支持 Responses API 和结构化输出。
- 如需直接获取作者时间线，可以在设置中单独开启 [X API](https://docs.x.com/x-api/users/get-posts) 并填写 Bearer Token。该渠道默认关闭，开启后按 [X 官方规则](https://docs.x.com/x-api/getting-started/pricing) 计费。首轮取最近 10 条，后续用 since_id 增量读取，保留回复和引用。
- 首次从合并时间线取最新 12 条分析，另补近期事件证据。此后只对新帖、补全的正文和失败任务调用模型。最近 150 条在面板显示。模型失败时数据保留并逐步延长重试间隔。首次同步和手动导入不弹通知，近期新增、核验成功且模型判定与重置有关的帖子会触发 macOS 系统通知。实际显示取决于系统的通知权限和专注模式。
- 模型只接收公开帖子及相关上下文。Codex CLI 模式使用只读临时会话，会消耗登录账号的额度。API 模式要求支持 [Responses API 结构化输出](https://developers.openai.com/api/docs/guides/structured-outputs)，填写包含版本路径的 API 地址、密钥和模型名。更换 API 地址需重新输入密钥。可选密钥以明文保存在仅当前用户可读写的本地数据库中，请勿分享数据目录或对外转发服务端口。
- 只有明确时刻才显示额外重置倒计时，时间到后仍等待公告。个人周期、剩余额度和重置卡数量通过 [Codex App Server](https://learn.chatgpt.com/docs/app-server) 的 account/rateLimits/read 只读获取。剩余额度增加可能来自常规周期、额度调整或额外重置，无法仅凭公告判断个人到账时间。程序不会使用重置卡。

## 开发与验证

后端使用 FastAPI、APScheduler 和 SQLite。前端使用 Vue 3、TypeScript、Tailwind CSS 和 ECharts。编译产物由后端直接托管。

```bash
# 构建面板并执行离线回归测试
npm --prefix web ci
npm --prefix web run build
.venv/bin/python -m unittest discover -s tests -v
```

测试用固定样本与模拟接口检查预告、时间换算、取消、去重、缓存、通知、API 和安全边界。它们不会发送真实通知或调用计费服务。
