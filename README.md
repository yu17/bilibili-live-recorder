# bilibili-live-recorder

Forked from [zachMelody/bilibili-live-recorder](https://github.com/zachMelody/bilibili-live-recorder).

A live stream recorder for Bilibili Live (live.bilibili.com). It watches any number of rooms, and when one goes live it saves the FLV stream and the danmaku (plus gifts, guards and SuperChats) side by side.

[B站](https://bilibili.com)直播录播姬。支持在未开播时监听房间，并在开播时自动开始录制。支持源视频流录制、弹幕录制，支持多房间同时监听/录制，每个房间的录制设定可以独立配置。登录信息默认直接从本机的 Chromium / Chrome 浏览器读取。

从[zachMelody/bilibili-live-recorder](https://github.com/zachMelody/bilibili-live-recorder)fork而来，之后整个程序基于`asyncio`重写：单进程，每个房间一个协程。

## 用法/Usage

### 安装/Setup

需要 git 和 [uv](https://docs.astral.sh/uv/)。依赖和虚拟环境由 uv 管理，需要 Python 3.11 或更新版本（本机没有时 uv 会自动下载）。

```
git clone --recurse-submodules git@github.com:yu17/bilibili-live-recorder.git
cd bilibili-live-recorder
uv sync
cp config.example.json config.json
```

连接弹幕服务器所用的[blivedm](https://github.com/yu17/blivedm)以 git submodule 的形式引入。如果 clone 时没有带`--recurse-submodules`，请先运行`git submodule update --init`再`uv sync`。

`config.json`不纳入版本管理，请从`config.example.json`复制一份后再修改。

### 运行程序

```
uv run run.py [-c <CONFIG_FILE>] [--cookies-browser] [--cookies-file] [--cookies-sessdata] [-v]
```

| 参数 | 说明 |
|------|------|
|`-c`, `--config`| 配置文件路径，默认读取当前目录下的`config.json`。 |
|`--cookies-browser`| 只使用本机浏览器（Chromium / Chrome）中的登录信息。 |
|`--cookies-file`| 只使用配置文件中`cookies_file`指定的 cookies 文件。 |
|`--cookies-sessdata`| 只使用配置文件中的`cookies_sessdata`。 |
|`-v`, `--verbose`| 输出调试日志。 |

三个`--cookies-*`参数都不加时，三种来源会按 浏览器、cookies 文件、SESSDATA 的顺序依次尝试。加了其中一个或几个时，只在选中的来源里查找（多个参数的先后顺序无所谓），详见下文“关于登录信息”。

按`Ctrl-C`（或发送`SIGTERM`）退出。程序会先把正在录制的文件写完整再结束；再按一次`Ctrl-C`则立即退出。

要让程序开机自动运行，见下文“作为 systemd 用户服务运行”。

### 配置文件设置

基本的配置格式可直接参考`config.example.json`。Root 下有两个 object，分别是`default`和`rooms`。`default`中的设置是每个房间的默认录制设定，没有对房间作额外设定时就使用这些设置。所有设置都可以省略，省略时使用下表中的默认值。

| Object | Type | Default | Explanation |
|--------|------|---------|-------------|
|`check_interval`| number | `300` | 每隔多少秒查询一次房间的开播状态。实际间隔会有±10%的随机浮动。开启弹幕录制时，开播通知会让程序立即检查，不必等到下一次查询；关闭弹幕录制时，这个数值决定了最坏情况下会错过多长的直播开头。不建议设置短于60秒。 |
|`saving_path`| string | `"files"` | 录像及弹幕的保存路径，相对或绝对路径均可。路径不存在时会自动创建。 |
|`capture_danmaku`| boolean | `true` | 是否录制弹幕。 |
|`cookies_file`| string | `""` | cookies 文件（Netscape `cookies.txt` 格式）的路径。留空表示不使用。 |
|`cookies_sessdata`| string | `""` | 手动填写的`SESSDATA` cookie 值。留空表示不使用。 |

`rooms`是一个 list，罗列每个想要监听/录制的房间。每个房间必须设置`room_id`（整数，短号或原房间号均可），其余设置均可选填，用来覆盖`default`中的值。

旧版配置文件里的`use_cookies`、`enable_inform`、`inform_url`、`capture_from_youtube`、`youtube_channel_id`不再有任何作用，留着也不会报错。其中`use_cookies`已经取消：只要填写了`cookies_file`或`cookies_sessdata`，程序就会把它们纳入查找。

### 关于登录信息 (cookies)

现在是否登录会直接影响录制结果：

- **画质**：B站对未登录用户限制画质。即使直播间提供原画，未登录时也只能拿到超清（720p 左右）的流。程序每次开始录制时都会在日志里写明实际取得的画质，被限制时会给出警告。
- **弹幕**：未登录时收到的弹幕用户名会被打码，UID 为 0。
- **付费直播**：需要已购买的账号才能获取直播地址。

每个房间的登录信息按以下顺序查找，使用第一个找到有效登录（`SESSDATA` cookie）的来源：

1. **本机浏览器**：依次检查`~/.config/chromium`和`~/.config/google-chrome`下的所有用户配置（`Default`、`Profile N`），使用第一个已登录B站的配置。只读取`bilibili.com`的 cookies。浏览器会自己更新 cookies，所以不需要手动维护。
2. **cookies 文件**：该房间的`cookies_file`。文件不存在、读取失败或其中没有未过期的`SESSDATA`时跳过。
3. **SESSDATA**：该房间的`cookies_sessdata`。手动复制的`SESSDATA`会在不知不觉中过期，所以排在最后。
4. 都没有时以未登录状态运行。

启动时可以用`--cookies-browser`、`--cookies-file`、`--cookies-sessdata`限定来源：加了哪些参数，就只在哪些来源里查找，其余的即使配置了也不会使用。选中多个时，它们之间仍按上面的顺序尝试。选中的来源里找不到登录信息时，程序会给出警告并以未登录状态运行，不会退回到没有选中的来源。

API 请求、弹幕连接使用同一份登录信息。日志中的`登录信息: ...`一行会说明当前用的是哪个来源。

注意：浏览器的 cookies 是加密保存的，密钥存放在桌面环境的密钥环（GNOME Keyring / KWallet）里。因此读取浏览器登录信息需要程序能访问当前用户的密钥环，并且密钥环已解锁：在桌面会话或 systemd 用户服务（`systemctl --user`）中可以，纯 SSH 登录或系统级服务中通常不行。读不到时浏览器这一步会被跳过（日志里会说明原因），之后一旦可读就会自动用上；在此期间请靠`cookies_file`或`cookies_sessdata`兜底。

#### 运行期间登录信息的变化

登录信息在程序运行期间会变：浏览器更新了 cookies、登录或退出了账号、密钥环解锁了、cookies 文件被替换了、配置文件里的登录设置改了。程序每30秒检查一次，不需要重启：

- 检查只在本机进行，比较的是浏览器 cookies 数据库、cookies 文件和配置文件的修改时间，有变化时才重新读取；上一次读取浏览器失败时（例如密钥环还没解锁）则每次都重试。检查本身不会向B站发送任何请求。
- 登录信息变化后，API 请求和直播流请求立即使用新的 cookies。
- 弹幕连接的身份在连接建立时就确定了，所以只在有必要时才重连：原先未登录（或登录已失效）而现在有了新的登录信息，或者换了账号。同一账号的 cookies 更新、登录信息消失都不会重连。重连会丢失一两秒的弹幕，正在写入的`.lar`文件会接着写。
- 配置文件中只有登录设置（`cookies_file`、`cookies_sessdata`）会在运行期间生效；房间列表和其它设置的改动仍需重启，日志会给出提示。

需要立即检查时，给程序发送`SIGUSR1`信号（作为 systemd 服务运行时即`systemctl --user reload`，见下文）。这会无视修改时间把所有来源重新读一遍，并在日志里写出各房间当前使用的登录信息。

### 作为 systemd 用户服务运行

`systemd/bilibili-live-recorder.service`是一份用户服务（user unit）的模板，用来在开机时自动启动程序。一次完整的部署：

1. 按上面“安装”一节准备好代码目录并执行过`uv sync`（服务启动时不会联网安装依赖）。
2. 准备一个数据目录，放入`config.json`（以及`cookies.txt`，如果用到）。配置里的相对路径（`saving_path`、`cookies_file`）都相对于这个目录，所以录像默认保存在它下面的`files/`里。
3. 安装并启用服务：

```
mkdir -p ~/.config/systemd/user
cp systemd/bilibili-live-recorder.service ~/.config/systemd/user/
# 编辑复制出来的文件：把 /path/to/bilibili-live-recorder 换成代码目录，
# 把 /path/to/recordings 换成数据目录，并确认 uv 的路径（command -v uv）
loginctl enable-linger          # 开机即启动，不必等用户登录
systemctl --user daemon-reload
systemctl --user enable --now bilibili-live-recorder
```

常用命令：

| 命令 | 作用 |
|------|------|
|`journalctl --user -u bilibili-live-recorder -f`| 查看日志。 |
|`systemctl --user reload bilibili-live-recorder`| 立即重新检查登录信息（即发送`SIGUSR1`），不影响录制。 |
|`systemctl --user restart bilibili-live-recorder`| 重启。更新代码，或修改了登录设置以外的配置之后需要。正在进行的录制会被中断：文件会完整保存，之后新开一个文件。 |

更新代码后，如果`pyproject.toml`或`uv.lock`有变化，先在代码目录里执行一次`uv sync`再重启。

模板里的`KillMode=mixed`不要去掉：默认设置下 systemd 和`uv run`会各发一次停止信号。程序对重复的`SIGTERM`不作反应，仍会把文件写完整，但没有必要多发一次。

### 录制行为

- 每次与直播流服务器的连接对应一个文件，文件名为`<年月日_时分>_<房间号>_<直播间标题>.flv`。连接中断（主播断流、网络问题等）后如果房间仍在直播，会新开一个文件继续录制；同一分钟内的第二个文件会加上`_2`后缀。已有的文件不会被追加或覆盖。
- 直播流超过30秒没有任何数据时视为中断，结束当前文件并重新检查房间状态。
- 轮播（主播下播后循环播放的录像）不会被录制。
- 流地址优先通过`getRoomPlayInfo`接口获取，失败时退回旧的`playUrl`接口；接口返回的多个 CDN 地址会依次尝试。
- 某个房间出错不影响其它房间，出错的房间会在等待一段时间后自动重新开始监听。

### 关于请求频率

程序对B站的请求是有意放慢的：所有房间共用一个限速器，任意两次 API 请求之间间隔 1.5–4 秒的随机时间；多个房间启动时相互错开几秒；查询间隔带随机浮动；出错后的重试间隔从10秒起逐次加倍，最长5分钟；弹幕连接断开后的重连同样逐步放慢。请不要把`check_interval`设得很短。

### 关于弹幕录制及其格式

使用[blivedm](https://github.com/yu17/blivedm)连接B站直播弹幕的 websocket 接口。开启弹幕录制的房间会在程序运行期间一直保持弹幕连接，但只有在录制期间收到的内容才会写入文件。

弹幕保存为与录像同名的`.lar`文件（Live Activity Record）。每行一条记录：

```
[<毫秒时间戳>][<类型>](<元数据>)<内容>
```

元数据的第一项总是相对于录像开始的秒数，用它可以把记录与录像对齐。

| 类型 | 格式 |
|------|------|
|`POP`| `(rel)人气值`。B站已停用人气值，现在恒为 1；这条记录只作为时间标记保留（每个文件以它开头，之后每次心跳写一条）。 |
|`DANMAKU`| `(rel,mode,font_size,color,msg_type)<uid,"用户名",用户等级,等级颜色,等级排名,舰队类型,房管,月费老爷,年费老爷,urank,用户名颜色><勋章名,勋章等级,勋章房间号,"勋章主播名",勋章颜色,特殊勋章>弹幕内容` |
|`GIFT`| `(rel,礼物名,礼物id,礼物类型,数量,动作,单价)<uid,"用户名",舰队等级>瓜子类型,瓜子总数` |
|`GUARD`| `(rel,礼物名,礼物id,数量,价格)<uid,"用户名",舰队等级>开始时间,结束时间` |
|`SUPERCHAT`| `(rel,礼物名,礼物id,背景色,价格背景色,开始时间,结束时间,持续秒数,价格)<uid,"用户名",用户等级,舰队等级>留言内容` |
|`REDPOCKET`| `(rel,礼物名,礼物id,红包类型,数量,动作,单价)<uid,"用户名",舰队等级>gold,金瓜子总数`。观众发出的红包，格式与`GIFT`相同，价格已由电池换算为金瓜子（1 电池 = 100 金瓜子）。 |
|`WATCHED`| `(rel)看过人数`。开播以来看过直播的累计人数（“N人看过”），每隔几秒更新一次。 |
|`ONLINE`| `(rel)在线人数,高能用户数`。当前在线人数与高能榜人数（实测两者相同），每隔几秒更新一次。 |
|`LIKES`| `(rel)点赞数`。开播以来的累计点赞数。 |
|`FANS`| `(rel)粉丝数,粉丝团人数`。主播的关注数与粉丝团人数，大约每分钟更新一次。 |
|`REDPOCKETDRAW`| `(rel,红包id)JSON`。红包开始抽奖：奖品列表（`awards`）、总价值（`total_price`）、结束时间等。 |
|`REDPOCKETWIN`| `(rel,红包id)JSON`。红包开奖：B站推送的中奖名单原样保存。 |

`REDPOCKETDRAW`与`REDPOCKETWIN`的内容是命令的`data`字段压成一行的 JSON（去掉了图片和链接字段，并同样做了 XML 转义）。中奖名单的结构还没有足够的样本确认，所以录制时不做拆解，原样保存。

文本内容中的`&`、`<`、`>`以 XML 转义形式保存。每个文件的第一条记录固定是`rel`为 0 的`POP`记录。

弹幕服务器推送的消息种类很多，哪些写入文件、哪些忽略，由`recorder/lar.py`末尾`LarHandler`的命令表决定：弹幕、礼物、上舰、SC 由 blivedm 解析后写入，红包（购买、抽奖、中奖名单）、看过人数、在线人数、点赞数、粉丝数由本程序解析；确认过没有记录价值的命令列在同一文件的`IGNORED_COMMANDS`里并注明了含义（例如`GIFT_COMBO`只是连击横幅，对应的礼物已经通过`SEND_GIFT`记录过，再记一次会重复计数）。两边都没有列出的新命令会在日志里以`unknown cmd`连同内容打印一次，据此可以判断是否需要加入。

`LAR_analysis.py`可以读取`.lar`文件并生成统计图：`public`生成弹幕密度与看过人数图（`.clipguide.png`），`sensitive`生成礼物/SC/上舰/红包收益图，`text`生成文字统计。红包金额单独统计，不计入总收益，以免和观众把红包里抽到的礼物送出时产生的礼物记录重复计算。它额外依赖 matplotlib 和 numpy：

```
uv run --group analysis LAR_analysis.py [public] [sensitive] [text] [concatenate] <LAR_FILE>...
```

## 开发/Development

```
uv run --group analysis pytest
```

测试全部在本地进行（`tests/fake_bilibili.py`模拟了B站的 API 和直播流服务器），不会向B站发送任何请求。

| 文件 | 内容 |
|------|------|
|`run.py`| 启动入口。 |
|`recorder/app.py`| 命令行参数、信号处理，为每个房间启动一个协程。 |
|`recorder/room.py`| 单个房间的全部逻辑：查询状态、录制直播流、管理弹幕连接。 |
|`recorder/api.py`| 用到的所有B站 HTTP 接口及其参数、返回字段的说明，以及请求限速器。 |
|`recorder/cookies.py`| 登录信息的来源与查找顺序。 |
|`recorder/watch.py`| 运行期间定时检查登录信息的变化，并响应`SIGUSR1`。 |
|`recorder/lar.py`| `.lar`文件格式，以及把 blivedm 的消息写入文件的 handler。 |
|`recorder/config.py`| 配置文件的读取与校验。 |
|`blivedm/`| 弹幕库（git submodule）。 |
