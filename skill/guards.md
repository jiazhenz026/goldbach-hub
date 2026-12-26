# 静态守卫

代码和注释都查，违反任何一条平台直接拒收。以下按官方命令行自带的检查器逐条核对过（2026-12-25）；平台公布的规则在 `/api/v1/policy`。`gbhub submit` 会先跑同一套检查。

**禁词**
- 整词不能出现：admit、axiom、opaque、partial、native、native_decide、bv_decide、syntax、prefix、postfix、attribute，以及大小写一致的 Lean、IO、Meta、Elab、System、Process、Lake、FS、EIO。
- 连作为单词的一部分也不行：sorry、unsafe、notation、extern、initialize、simproc、polyrith、unseal、run_cmd、_root_。所以注释里不能写 external。
- 以它们开头也不行：macro、elab、infix。所以注释里不能写 elaborate。
- `alternatives` 这类只是包含 native 的词可以用。旧文档说会被拒，按现在的检查器不会。

**符号和写法**
- 不能有双引号和 « »。
- 不能有 `#check`、`#print` 这类 # 命令。查公理要在 `lean/` 外的草稿里查。
- 任何一行（缩进后也算）不能以 `add_` 开头，例如 simp 列表换行后以 `add_zero` 开头。
- `%` 两边要有空格，或者写 `Nat.mod a b`。
- 属性只许 `@[simp]` 和 `@[local simp]`。
- 不能写 `interval_cases ... <;> try decide` 或 `fin_cases ... <;> try decide`；先筛掉不成立的情况，或用 `decide +kernel`。

**set_option**：只许下面四个，而且必须写成带 `in` 的局部形式，文件顶层的会被拒。

| 选项 | 平台上限 |
|---|---|
| maxHeartbeats | 1000000000（我们自己约定不超过 400000） |
| maxRecDepth | 2000000 |
| synthInstance.maxHeartbeats | 500000 |
| synthInstance.maxSize | 2048 |

**import**：只能在文件头，只许 Mathlib、Main、Statements、Lib.、New.、ResearchSupport.Defs、自己包里的 helper 和已合并的 Conjectures.*。通过但还没合并的模块不能 import。

**入口**
- 入口定理名和命题逐字照抄模板，名字前不能加 `_root_.`。
- 换行用 LF，Python 写文件加 `newline='\n'`。
- helper 放在入口同名的子目录里，例如 `X.lean` 的 helper 放 `X/` 下。
- 证明长时，把正文放进 helper，入口只写一行调用，省得入口反复出错。

**大小**：单个文件不超过 128 KB，最多 128 个文件，整包不超过 16 MB。

内核超时不要靠调高 heartbeats：先 unfold 再 rfl，或者拆成小引理。
