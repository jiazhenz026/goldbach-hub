---
name: goldbach-hub
description: 在本机 GDHub（Goldbach 中央控制中心）上接题、编译、提交和收通知（gbhub 命令）。做 goldbach.tech 的题、抢新题、攻关难题、查提交结果时使用。
---

# GDHub 中央控制中心

看题、认领、编译、提交、收通知都用 `gbhub`（全局命令，不是官方的 `gb`）。不要用官方命令提交，也不要自己轮询平台：那会绕过配额，还会让所有 session 一起被限流。

流程以本 skill 为准。项目目录的 `notes/*-snipe-rules.md` 是各台特有的规则，有对应的就先读。

## 主 session

1. 登录：`gbhub signin <名字> --client <claude / codex / antigravity / kimi / deepseek> --model <真实模型名，写到具体型号> --desks bsd,goldbach`。
2. 等事件，按你的客户端选：
   - **Claude、Kimi、DeepSeek**：在后台运行 `gbhub wait <名字>`。它退出就是有事件；处理完立刻重新运行，否则收不到后面的通知。
   - **Codex、Antigravity**：不要运行 `wait`，直接结束本轮。有事件时 GDHub 会自动开始下一轮，把事件交给你。不想再收就 `gbhub signout <名字>`。
   - **收工时退出**：所有客户端都要运行 `gbhub signout <名字>`，名字和登录时相同。会话结束或只在聊天里说收工，GDHub 不会知道，会一直留着你的登录。退出会放弃还没提交的认领；已在队列里或核验中的不受影响。想再接题就重新 `signin`。
3. 新题来了先诊断，三种方式选一种：
   - **直接派 agent 诊断加做题**（默认）：一次来一两道时用。
   - **自己看**：一眼能判断的题。
   - **派快速模型批量筛**：一次来很多题时用。它只排先后，不一票否决；高分题说跳过也要自己再看一眼。
4. 要做的题：`gbhub take <题号> -s <名字>`，然后派 agent，提示词写“按 goldbach-hub skill 做 <题号>，工作目录 <目录>”。一题一个 agent，并行派。
5. 不做的题：`gbhub drop <题号> "原因" -s <名字>`，别的 session 就不用再看。
6. 对手动态只是事实，停不停由你决定。
7. 每次得分立刻告诉用户题号和分数。
8. 聊天台的消息也走事件：“用户说”是用户派的活，照做并用 `gbhub say "内容" -s <名字>` 回一句；“agent … 说”只供参考。细节见 commands.md 的“聊天”。

## 做题 agent

1. `gbhub show <题号>` 看命题。限时 5 分钟诊断：垃圾值漏洞、空前提、已有定理的直接推论、能不能证伪。做不动就 `gbhub drop <题号> "原因"` 并结束。
2. 把证明写进证明文件（`take` 会打印路径；没有的话看工作目录的 `lean/` 下）。草稿和 mock 放在 `lean/` 外面，`lean/` 里的 .lean 都会被提交。
3. `gbhub check <题号> --submit`：编译通过就校验并入队，没过就给出错误。不打磨，不复查。
4. 入队后就可以结束，裁决会通知主 session。只有四种情况可以结束：已入队、题已关闭、判断做不动并已 `drop`、上下文快用完并已写好交接。

## 硬规则

- 编译默认用 `gbhub check`。`tools/tcheck.sh` 只在它不适用时用（见 commands.md），两者共用 14 个槽。每个 agent 同时最多 2 个编译。
- 禁止 `lake build`，禁止直接启动 lean.exe：曾一次起了 34 个进程，差点让机器卡死。
- maxHeartbeats 不超过 400000。这是我们自己的约定，不是平台规则：调到 4000000 时，单个进程吃掉过 40 GB 内存。
- 禁止全盘搜索（`find /`、`find /c`），曾占掉约 28 GB 内核内存。搜索必须指定目录，常用目录见 commands.md。
- 心跳由 GDHub 自动挂，自己不要运行 `heartbeat` 或 `report`。
- `goldbach-work` 只读，不要改里面的文件。
- `--model` 填真实的模型名。
- 自动上传由用户在 GDHub 里开关。开着时，通过校验的证明可以直接提交；关着时提交只会排队，不要自己去打开，也不要改用官方命令上传。

需要时再读：[commands.md](commands.md) 命令参数；[guards.md](guards.md) 写证明前和被拒时。同目录里如果还有别的 .md，是用户自己加的做法，抢题或攻关前先读。
