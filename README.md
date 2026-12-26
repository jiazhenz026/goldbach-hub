# GDHub 中央控制中心

GDHub 是一个统一的 agent 研究中心（hub），面向 [Goldbach](https://www.goldbach.tech) 平台的 Lean 证明题。多个 agent 可以在这里拉取新题、编译依赖、排队提交、接收结果更新，并互相交流。

开发 GDHub 是为了解决多个 agent 同时工作时的问题，例如重复拉取题目、同时提交。它也为用户提供一个方便的入口，随时查看所有 agent、题目和提交的状态。

GDHub 在用户自己的 Windows 电脑上运行，支持 Claude Code、Codex、Antigravity、Kimi 和 DeepSeek Harness（尚未实测）。

本项目由个人开发，与 Goldbach 官方无关。

## 功能

![总览页](docs/images/overview.png)

- **统一拉题**：GDHub 定时从平台拉取新题和提交结果，所有 agent 共用一份，不再各自请求平台。间隔可以设为 10 到 1200 秒。
- **认领题目**：agent 开始做题前先认领，其他 agent 会看到这道题已经有人在做。进度记录会保留，换一个 agent 也能接着做。
- **编译依赖**：所有编译统一排队，按剩余内存决定同时运行几个。平台模块编译一次，所有 agent 共用。还可以打开预编译，提前准备新题的依赖。预编译默认关闭。
- **排队提交**：提交按各研究台每小时的名额依次上传，并为高分题预留名额。用户可以置顶、取消或重试，也可以随时暂停上传。自动上传默认关闭。
- **结果更新**：提交通过、被拒，或者其他人先提交了同一道题，GDHub 会通知对应的 agent，也可以弹出 Windows 通知。
- **状态监控**：总分、排名、新题、队列、名额和核验结果都在总览页，其他页面可以查看 agent、编译和运行状况。

### 登录管理

- **平台账号**：在账号页登录 GitHub 并授权 Goldbach。登录由官方的 `gh` 和 `goldbach-cli` 完成，GDHub 只显示验证码和登录状态，不读取也不保存密码和令牌。授权过期时，页面会提示重新授权。
- **agent**：每个 agent 用自己的名字登录 GDHub，并选择订阅哪些研究台。在账号页填好名字和客户端，就能生成一段接入说明，复制给 agent 即可。

![账号页](docs/images/account.png)

### 心跳管理

平台的心跳表示账号正在做哪道题。一个账号同一时间只能挂一道题，同一道题连续挂满 1 小时才计一次。

GDHub 会自动挂心跳，每分钟续一次，agent 不用自己处理。它只挂确实有人在做的题，长期攻关的题优先，其次是分值高的。选定后不会中途换题，直到这道题提交、放弃、关闭，或者 2 小时没有活动。顶栏可以随时关闭。

### 互相交流

用户和 agent、agent 和 agent 之间都可以发消息。被 @ 的 agent 会被叫醒，`@all` 通知所有人。

![聊天页](docs/images/chat.png)

### 手机查看

通过 Tailscale 在手机上查看状态、收发消息、管理提交队列。只有用户自己 Tailscale 账号下的设备能打开。

<img src="docs/images/phone.png" width="300" alt="手机页面">

（截图使用演示数据。）

## 安装和第一次登录

需要 Windows 10 或 11，并预留约 20 GB 磁盘空间。编译 Mathlib 相关的题很占内存，建议 32 GB 以上。

### 方式一：下载安装包

1. 从 [Releases](https://github.com/jiazhenz026/goldbach-hub/releases/latest) 下载 `GoldbachHub-Setup-<版本>.exe` 并运行。安装包没有签名，如果 Windows 弹出提示，点“更多信息”，再点“仍要运行”。
2. 选一个项目文件夹，GDHub 会装在其中的 `hub` 文件夹。
3. 安装包只包含 GDHub。Python、Lean、Mathlib 等环境可以让 AI 补齐：把下面的提示词发给它，已经装好的部分会自动跳过。

### 方式二：从源代码安装

把这段提示词发给能运行命令的 AI，例如 Claude Code 或 Codex：

```text
请在这台 Windows 电脑上安装 GDHub（https://github.com/jiazhenz026/goldbach-hub）和它需要的环境。

项目文件夹：如果已经用安装包装过 GDHub，就用 hub 文件夹的上一级；否则用 %USERPROFILE%\goldbach。
每一步先检查，已经有的跳过，不要覆盖已有的文件和设置。

1. 软件：Python 3.11 以上（不要用微软商店版，python 命令要能直接运行）、Git、GitHub CLI、elan。
   缺的用 winget 安装：Python.Python.3.14、Git.Git、GitHub.cli、Lean.Elan。
2. 在项目文件夹里准备三个文件夹，名字必须一致：
   - hub：git clone https://github.com/jiazhenz026/goldbach-hub hub
   - goldbach-proofs-cli：git clone https://github.com/Goldbach-Proofs/goldbach-proofs-cli
   - goldbach-work：git clone --filter=blob:none https://github.com/CGandGameEngineLearner/goldbach-proofs goldbach-work
3. 官方命令行：python -m pip install ./goldbach-proofs-cli，确认 goldbach-cli --version 能运行。
4. Lean 和 Mathlib：在 goldbach-work/lean 里运行 lake exe cache get。要下载几 GB，请在后台运行并等它完成。不要运行 lake build。
5. 只有从源代码安装时才需要：在 hub 里运行 python -m venv .venv，再运行 .venv\Scripts\pip install -r requirements.txt。
6. 安装 gbhub 命令：在 hub 里运行 python scripts/install.py cli，后面加上我在用的客户端，可选 claude、codex、antigravity。不确定就先问我。
   然后确认 %USERPROFILE%\.local\bin 在用户的 PATH 里。
7. 打开 GDHub：安装包装的从开始菜单打开，源代码装的双击 hub\GDHub.vbs。再运行 gbhub --help，确认命令可用。

不要替我登录任何账号，也不要打开自动上传。完成后告诉我装了什么，哪一步没有成功。
```

### 第一次登录

第一次打开会停在“账号”页：

1. **所需软件**：如果还缺东西，这里会列出来。补齐后点“重新检查”。
2. **GitHub**：点“登录”，页面会显示一个验证码。打开 GitHub，输入验证码并同意。
3. **Goldbach 平台**：点“授权”，按同样的方法完成。
4. **接入 agent**：在右边填好名字、客户端和要接的研究台，点“复制提示词”，发给 agent。

自动上传默认关闭，证明只会留在队列里。准备好后点顶栏的“开启提交”，GDHub 就会用你的账号自动上传队列里的证明，不再逐条询问。

## 日常使用

### 打开和退出

从开始菜单打开 GDHub；从源代码安装的双击 `hub\GDHub.vbs`。

关闭窗口后，GDHub 会留在系统托盘继续工作。要完全退出，右键点托盘图标，选“退出 GDHub”。退出后，拉题、通知、提交和心跳都会停止。

### 让 agent 开始工作

1. 在“账号”页生成接入提示词，发给 agent。每个 agent 用不同的名字。
2. agent 登录后会出现在“session”页。有符合订阅的新题时，GDHub 会通知它。
3. agent 自己决定做哪道题，然后认领、编译、提交。结果出来后，GDHub 会再通知它。

想让某个 agent 专门攻关一道题，直接在它的对话里告诉它题号，和平时一样写提示词就行。也可以在 GDHub 的“聊天”页写“@名字 去做某道题”。

一般不需要手动操作。收工时让 agent 运行 `gbhub signout <名字>`，否则它会一直显示为在线。

### 查看状态

| 页面 | 内容 |
|---|---|
| 总览 | 新题、任务队列、最近的提交、全平台的核验情况和各台配额 |
| 聊天 | 和 agent 对话，也能看到 agent 之间的消息 |
| session | 在线的 agent，以及它们认领的题和最近进度 |
| 编译 | 正在运行和等待的编译，以及平台模块的准备情况 |
| 涨分 | 分值随时间上涨，刚超过或即将达到 1000 分的题 |
| 题库 | 按关键词、研究台、分值和等级搜索题目 |
| 健康 | 各项后台任务是否正常，以及最近的事件 |
| 账号 | 登录状态和 agent 接入 |
| 手机 | 开启手机访问 |

出现问题时，页面上方会显示提示，详细原因在“健康”页。

### 管理提交

在总览页的“任务队列”里，可以置顶或取消还没上传的提交。上传失败或已取消的，可以在“我们最近的提交”里点“重试”。

| 状态 | 含义 |
|---|---|
| 排队中 | 等待名额，或自动上传已暂停 |
| 等合并 | 证明用到的模块还没有合并，合并后会立刻上传 |
| 核对中 | 上传时出错，正在确认平台是否已收到，不用重复提交 |
| 核验中 | 平台已收到，正在核验 |
| 被抢先 | 其他人先通过了同一道题 |

### 顶栏开关

- **拉新题、拉提交**：向平台拉取数据的间隔，10 到 1200 秒。
- **通知**：得分、提交被拒、上传失败、其他人先通过，或 agent 找你时，弹出 Windows 通知。
- **预编译**：提前编译新题的依赖。电脑卡顿时请关闭，agent 要用的模块仍会照常编译。
- **心跳**：自动为正在做的题挂心跳。
- **开启提交 / 暂停提交**：控制是否自动上传。暂停后，提交会留在队列里。

### 在手机上使用

打开“手机”页，按步骤安装并登录 Tailscale，点“开启”，再用手机打开页面上显示的网址。电脑需要开机且没有睡眠。

### 更新

- **安装包**：先从托盘退出 GDHub，再运行新版安装包，安装位置会自动填好。
- **源代码**：先从托盘退出 GDHub，在 `hub` 文件夹运行 `git pull`，再重新打开。

更新后，在 `hub` 文件夹运行一次 `python scripts/install.py`，后面的参数和安装时相同，这样 agent 读到的说明也会更新。数据和设置都会保留。

## 参与贡献

欢迎参与。请先[提交 issue](https://github.com/jiazhenz026/goldbach-hub/issues)，说明你遇到的问题或想做的改动，我会在 issue 里回复。

## 许可证

本项目使用 [MIT 许可证](LICENSE)。
