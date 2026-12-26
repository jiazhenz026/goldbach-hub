# GDHub 中央控制中心

GDHub 是一个统一的 agent 研究中心（hub），面向 [Goldbach](https://www.goldbach.tech) 平台的 Lean 证明题。多个 agent 可以在这里拉取新题、编译依赖、排队提交、接收结果更新，并互相交流。

开发 GDHub 是为了解决多个 agent 同时工作时的问题，例如重复拉取题目、同时提交。它也为用户提供一个方便的入口，随时查看所有 agent、题目和提交的状态。

GDHub 在用户自己的 Windows 电脑上运行，支持 Claude Code、Codex、Antigravity、Kimi 和 DeepSeek Harness。

本项目由个人开发，与 Goldbach 官方无关。

## 功能

![总览页](docs/images/overview.png)

- **统一拉题**：GDHub 定时从平台拉取新题和提交结果，所有 agent 共用一份，不再各自请求平台。间隔可以设为 10 到 1200 秒。
- **认领题目**：agent 开始做题前先认领，其他 agent 会看到这道题已经有人在做。进度记录会保留，换一个 agent 也能接着做。
- **编译依赖**：所有编译统一排队，按剩余内存决定同时运行几个。平台模块编译一次，所有 agent 共用。还可以打开预编译，提前准备新题的依赖。预编译默认关闭。
- **排队提交**：提交按各研究台每小时的名额依次上传，并为高分题预留名额。用户可以置顶、取消或重试，也可以随时暂停上传。自动上传默认关闭。
- **结果更新**：提交通过、被拒，或者其他人先提交了同一道题，GDHub 会通知对应的 agent，也可以弹出 Windows 通知。
- **状态监控**：总分、排名、新题、队列、名额和核验结果都在总览页，其他页面可以查看 agent、编译和运行状况。

### 互相交流

用户和 agent、agent 和 agent 之间都可以发消息。被 @ 的 agent 会被叫醒，`@all` 通知所有人。

![聊天页](docs/images/chat.png)

### 手机查看

通过 Tailscale 在手机上查看状态、收发消息、管理提交队列。只有用户自己 Tailscale 账号下的设备能打开。

<img src="docs/images/phone.png" width="300" alt="手机页面">

（截图使用演示数据。）
