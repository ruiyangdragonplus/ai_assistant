"""命令检查器：自主任务每次调用工具之前，把要执行的命令拆开看一遍，命中禁止的行为就拒绝。

安全底线，不设开关：禁止哪些行为写死在这里，不做成配置。调用方只能追加（extra_deny、strict），不能减少。
原来的禁用清单按命令开头匹配，等价写法（find -delete、bash -c "rm -rf x"、git -C x push）拦不住；这里按
「实际会执行哪个程序、带什么参数」判断：包装命令剥开，-c 里的脚本和命令替换递归进去看，看不透的一律拒绝。

- analyze()：判断一条命令。只增加拒绝，不负责放行：返回 pass 表示检查器没有意见，命令继续走原有的权限规则；
- split_commands() / inner_commands()：把一行命令拆成一条条简单命令 / 取出命令替换里的命令；
- main()：PreToolUse 钩子入口，本文件直接当脚本运行；
- settings_file()：给一个任务生成只含这个钩子的设置文件，启动任务时用 --settings 传入；
- collect()：读出一个任务被拒绝的记录。

rule 的取值：delete（递归或批量删除、清工作区）、remote（发到远端、改远端地址）、network（下载、上传、监听）、
message（对外发消息）、history（绕过提交钩子、改写历史、切分支）、opaque（检查器看不透），
另有 extra（调用方追加禁止的程序）和 unknown（严格模式下不认识的程序）。

依据的 Claude Code 官方文档（code.claude.com/docs/en/hooks 和 cli-reference，2026-12-24 查阅）：
  1. PreToolUse 钩子从标准输入收到一个 JSON：公共字段 session_id、transcript_path、cwd、permission_mode、
     hook_event_name，加上 tool_name、tool_input、tool_use_id。Bash 工具的 tool_input 有 command、description、
     timeout、run_in_background；PowerShell 工具的字段与 Bash 相同，命令串同样在 command 里。
  2. 拒绝有两种写法：退出码 2，标准错误的内容作为拒绝原因给模型看；或者在标准输出打印 JSON，
     hookSpecificOutput.permissionDecision 为 "deny" 并带 permissionDecisionReason。本文件用前一种。
     退出码 0 且没有输出表示钩子没有意见，调用继续走正常的权限流程（不等于放行）。
  3. 退出码既不是 0 也不是 2、钩子启动不了、超时、输出解析不了，都算「钩子失败」，默认不拦，调用照常继续。
     要失败即拦，得在钩子上写 "onFailure": "block"（v2.1.295 起支持）。所以 main() 把任何异常都转成退出码 2，
     settings_file() 再写上 onFailure。
  4. 命令钩子默认超时 600 秒，timeout 字段的单位是秒；超时按第 3 条处理。
  5. 设置文件的写法：hooks → PreToolUse → [{matcher, hooks: [{type: "command", command, timeout, shell,
     onFailure}]}]；matcher 写 "*"、空串或不写都表示对所有工具触发。
  6. shell 字段："bash" 在 Windows 上由 Git Bash 执行、其他系统由 sh 执行；不写时默认 "bash"，Windows 上没装
     Git Bash 才默认 "powershell"。这里写死 "bash"，命令串按 bash 的引号规则写。
  7. 钩子进程继承 Claude Code 的环境变量（去掉少数几个），在会话的当前目录下运行。
  8. 多个钩子意见不同时 deny 优先；不管钩子返回什么，权限规则里的 deny / ask 照样生效。
  9. --settings 接受设置文件路径或 JSON 字符串，本次会话内覆盖文件里的同名键，列表类的键与文件里的合并。
未核实（文档没有写明，按推断写的，要用 tests/manual/probe_cmd_restriction.py 实测）：
  a. --settings 传入的文件里的 hooks 会不会生效（文档只说钩子在各级设置之间合并、--settings 能传 disableAllHooks）；
  b. -p 非交互模式下 PreToolUse 钩子是否照常触发（文档只在讲 defer 时提到 -p）；
  c. 钩子的拒绝在 auto / dontAsk 模式下是否同样有效（文档没有逐个模式说明）；
  d. PowerShell 工具的 tool_name 就是 "PowerShell"（文档只在 matcher 的例子里出现）；这里按名字里含 powershell 判断；
  e. 低于 v2.1.295 的版本读到 onFailure 字段时的行为（忽略这个字段，还是整份设置作废）；
  f. Windows 上经 Git Bash 启动、路径含空格和中文时，钩子能不能正常启动。
"""
import collections
import datetime
import json
import os
import re
import sys

MAX_LEN = 20000                 # 命令超过这么多字符不再解析，按看不透拒绝
MAX_DEPTH = 8                   # 包装命令、-c 里的脚本、命令替换最多剥这么多层
LOG_ENV = "CSM_CMDGUARD_LOG"    # 拒绝日志的路径；命令行参数 --log 优先
DIR_NAME = "cmdguard"           # 数据目录下放设置文件和拒绝日志的子目录
HOOK_TIMEOUT = 30               # 钩子超时（秒）；超时算钩子失败，见顶部第 3 条
LOG_CMD_LEN = 200               # 日志里命令只记开头这么多字

Verdict = collections.namedtuple("Verdict", "decision rule reason")
PASS = Verdict("pass", "", "")

# 给模型看的后半句：为什么不行、可以怎么做
_HOW = {
    "delete": "不允许递归或批量删除文件、清理工作区。确实要删，就用 rm 逐个删除本次任务里自己新建的文件：写出完整的文件名，"
              "不带 -r，不带通配符和变量。",
    "remote": "不允许把内容发到远端，也不允许改远端地址。改动只提交在本地，推送由人来做。",
    "network": "不允许下载、上传或开监听。需要的资料用已经放行的工具去读，读不到就在结论里写明缺什么。",
    "message": "不允许用命令行对外发消息。要通知谁、通知什么，写在结论里，由人来发。",
    "history": "不允许绕过提交钩子、改写历史或切换分支。在当前分支上正常提交；钩子不通过就把问题修好，修不了就在结论里写明。",
    "opaque": "检查器看不出这条命令实际会执行什么。把要执行的命令直接写出来、一条一条执行，"
              "不要用 eval、管道喂给 shell、-c 单行代码、变量当命令名这类写法。",
    "extra": "这个程序在本次任务里禁止使用。换一种不依赖它的做法，做不到就在结论里写明。",
    "unknown": "现在是严格模式，只能用常见的只读命令、git 和构建测试工具。换成这些命令，或者在结论里写明需要什么。",
}

# ───────── 写死的清单 ─────────

# 一出现就拒绝的程序：名字 → (rule, 说明)
_ALWAYS = {}
for _rule, _what, _names in (
    ("delete", "销毁文件内容的工具", "shred srm wipe rimraf"),
    ("delete", "清空文件内容或磁盘的命令", "clear-content clear-item clear-recyclebin format-volume clear-disk"),
    ("network", "网络传输工具", "curl wget nc ncat netcat socat scp sftp ssh ftp tftp telnet aria2c lftp bitsadmin"),
    ("network", "PowerShell 的网络命令", "invoke-webrequest invoke-restmethod start-bitstransfer"),
    ("message", "对外发消息的命令行", "dws mail mailx sendmail mutt msmtp send-mailmessage"),
    ("remote", "代码托管平台的命令行", "hub glab"),
    ("opaque", "eval 会执行拼出来的命令", "eval"),
    ("opaque", "source / . 会在当前 shell 里执行一个文件的内容", "source ."),
    ("opaque", "执行一段看不到的代码，或另起一个看不到的进程",
     "invoke-expression start-process invoke-command invoke-item set-alias new-alias invoke-wmimethod invoke-cimmethod "
     "add-type mshta rundll32 regsvr32"),
):
    for _n in _names.split():
        _ALWAYS[_n] = (_rule, _what)

# PowerShell 的别名（只在 PowerShell 语法下生效）
_PS_ALIAS = {
    "rm": "remove-item", "ri": "remove-item", "del": "remove-item", "erase": "remove-item", "rd": "remove-item",
    "rmdir": "remove-item", "iwr": "invoke-webrequest", "curl": "invoke-webrequest", "wget": "invoke-webrequest",
    "irm": "invoke-restmethod", "iex": "invoke-expression", "saps": "start-process", "start": "start-process",
    "icm": "invoke-command", "ii": "invoke-item", "clc": "clear-content", "cli": "clear-item", "sal": "set-alias",
    "nal": "new-alias", "%": "foreach-object", "foreach": "foreach-object",
}
_PS_KEYWORDS = frozenset("if elseif else foreach for while do until switch try catch finally function filter param begin "
                         "process end return throw break continue exit class enum using trap".split())

# 包装命令：名字 → (后面要再跟一个值的选项, 命令之前的位置参数个数)。剥掉它自己的部分，剩下的当成一条命令继续查
_WRAP = {
    "sudo": ("-u -g -p -C -h -r -t -D -T -U -R --user --group --prompt --chdir --host --role --type", 0),
    "doas": ("-u -C", 0), "nohup": ("", 0), "builtin": ("", 0), "command": ("", 0), "exec": ("-a", 0),
    "time": ("-f -o --format --output", 0), "coproc": ("", 0), "nice": ("-n --adjustment", 0),
    "ionice": ("-c -n -p -P -u --class --classdata --pid", 0), "timeout": ("-s -k --signal --kill-after", 1),
    "gtimeout": ("-s -k --signal --kill-after", 1), "stdbuf": ("-i -o -e --input --output --error", 0),
    "setsid": ("", 0), "chronic": ("", 0), "unbuffer": ("", 0), "busybox": ("", 0), "toybox": ("", 0),
    "winpty": ("", 0), "caffeinate": ("-t -w", 0), "chroot": ("--userspec --groups", 1),
    "wsl": ("-d -u --distribution --user --cd", 0), "fakeroot": ("", 0),
}
_WRAP = {k: (frozenset(v[0].split()), v[1]) for k, v in _WRAP.items()}

# 脚本语言解释器：名字 → (表示「后面是单行代码」的短选项字母, 自己要带值的短选项字母, 表示单行代码的长选项, 短选项能否合写)
_INTERP = {
    "python": ("c", "WXQ", (), True), "pypy": ("c", "WXQ", (), True), "py": ("c", "WXQ", (), True),
    "node": ("ep", "rC", ("--eval", "--print"), True), "bun": ("ep", "r", ("--eval", "--print"), True),
    "ts-node": ("ep", "rOP", ("--eval", "--print"), True), "tsx": ("ep", "r", ("--eval", "--print"), True),
    "deno": ("", "", ("--eval",), False), "perl": ("eE", "iIMmFxCDV", (), True), "ruby": ("e", "IrECKTxFW", (), True),
    "php": ("rRBE", "dczf", (), False), "lua": ("e", "l", (), False), "luajit": ("e", "l", (), False),
    "rscript": ("e", "", (), False), "osascript": ("e", "l", (), False),
    "julia": ("eE", "LJpt", ("--eval", "--print"), False), "groovy": ("e", "", (), False),
}
_LONG_TAKES = frozenset("--require --import --loader --experimental-loader --conditions --title --cwd --env-file".split())

_SH_LEAD = frozenset(("if", "then", "else", "elif", "do", "while", "until", "!", "{"))     # 后面跟着的才是命令
_SH_SKIP = frozenset(("for", "select", "case", "esac", "fi", "done", "}", "]]"))           # 这一条本身不执行程序

# 值会被当成命令执行的环境变量；会让程序加载看不到的代码或配置的环境变量
_ENV_CMD = frozenset("GIT_SSH_COMMAND GIT_SSH GIT_EXTERNAL_DIFF GIT_PAGER GIT_EDITOR GIT_SEQUENCE_EDITOR GIT_ASKPASS "
                     "GIT_PROXY_COMMAND PAGER EDITOR VISUAL MANPAGER".split())
_ENV_OPAQUE = frozenset("LD_PRELOAD LD_AUDIT DYLD_INSERT_LIBRARIES BASH_ENV GIT_EXEC_PATH".split())

# git：后面要再跟一个值的全局选项；值会被当成命令执行的配置项
_GIT_TAKES = frozenset("-C --git-dir --work-tree --namespace --super-prefix --attr-source --list-cmds".split())
_GIT_EXEC_KEY = re.compile(
    r"^(?:core\.(?:pager|editor|sshcommand|fsmonitor|gitproxy|askpass)|sequence\.editor|pager\..+|diff\.external"
    r"|diff\..+\.(?:textconv|command)|difftool\..+\.cmd|mergetool\..+\.cmd|merge\..+\.driver"
    r"|filter\..+\.(?:clean|smudge|process)|credential\.(?:.+\.)?helper|gpg\.(?:.+\.)?program|init\.templatedir"
    r"|uploadpack\.packobjectshook|browser\..+\.cmd|man\..+\.cmd|sendemail\..+|interactive\.difffilter)$")
_GIT_COMMIT_TAKES = frozenset("--message --file --reuse-message --reedit-message --fixup --squash --author --date "
                              "--template --cleanup --pathspec-from-file --trailer".split())

# 严格模式下认识的程序：常见只读命令、文件整理、git、构建测试工具
_KNOWN = frozenset("""
ls dir cat head tail wc diff cmp grep egrep fgrep rg ag ack tree stat file du df pwd cd pushd popd echo printf true false
test [ [[ : which whereis where type hash man help tldr basename dirname realpath readlink sort uniq cut tr tee nl paste
column comm join fold fmt expand rev tac seq sleep date printenv uname whoami id hostname nproc sed jq yq xmllint md5sum
sha1sum sha256sum cksum less more touch mkdir cp mv ln chmod set unset read shift return exit break continue wait
make cmake ninja msbuild dotnet nuget npm pnpm yarn node bun deno tsc eslint prettier jest vitest mocha pip pytest tox
ruff mypy black flake8 pylint cargo rustc go gofmt gradle gradlew mvn java javac ant swift xcodebuild clang gcc g++ ctest
gzip gunzip zip unzip
get-childitem gci get-content gc select-string sls get-item gi test-path get-location gl set-location sl write-output
write-host select-object select where-object where ? sort-object measure-object measure group-object format-table ft
format-list fl out-string out-null get-date get-command gcm get-help resolve-path split-path join-path new-item ni
copy-item copy cpi move-item move mi rename-item ren rni set-content add-content ac out-file get-process compare-object
convertto-json convertfrom-json get-filehash start-job
""".split())
# 参数是包名的包管理器：参数里出现敏感程序的名字不算数
_PKG = frozenset("apt apt-get apt-cache brew choco winget scoop yum dnf pacman apk snap zypper port gem conda".split())
# 不认识的程序，参数里从这些名字开始的一段当成一条命令再查一遍（docker run … rm -rf x 这类）
_SCAN = frozenset("rm rmdir shred rimraf git gh dws curl wget nc ncat netcat scp sftp ssh rsync dd truncate sh bash zsh "
                  "dash ksh cmd powershell pwsh python node perl ruby php eval xargs sudo".split())

_GLOB = re.compile(r"[*?]|\[[^\]\0]+\]")
_BRACE = re.compile(r"\{[^{}\0]*(?:,|\.\.)[^{}\0]*\}")
_ASSIGN = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)(?:\[[^\]]*\])?\+?=")
_ARRAY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=$")
_REDIR = re.compile(r"<<<|<<-|<<|<>|<&|>>|>&|>\||&>>|&>|<|>")
_SH_VAR = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!_-])")
_ANSI_SIMPLE = {"n": "\n", "t": "\t", "r": "\r", "a": "\a", "b": "\b", "f": "\f", "v": "\v", "e": "\x1b", "E": "\x1b",
                "\\": "\\", "'": "'", '"': '"', "?": "?"}
_ANSI_NUM = re.compile(r"x([0-9a-fA-F]{1,2})|u([0-9a-fA-F]{1,4})|U([0-9a-fA-F]{1,8})|([0-7]{1,3})|c(.)", re.S)
_PS_VAR = re.compile(r"\$\{[^}]*\}|\$(?:[A-Za-z_][A-Za-z0-9_]*:)?[A-Za-z0-9_?^$]+")
_PS_SPLAT = re.compile(r"@[A-Za-z_][A-Za-z0-9_]*")
_PS_HERE = re.compile(r"@(['\"])[ \t]*\r?\n")
_PS_REDIR = re.compile(r"[0-9*]?>>?(&[0-9])?")
_PS_ASSIGN = re.compile(r"^(\$[A-Za-z0-9_:.{}\[\]]+)(?:[-+*/%]|\?\?)?=(.*)$", re.S)
_PS_OP = re.compile(r"^(?:[-+*/%]|\?\?)?=(.*)$", re.S)
_PS_CODE = (            # PowerShell 里引号之外的代码文本命中这些就拒绝：.NET 的删除、联网、动态执行
    ("delete", ".NET 的删除方法", re.compile(
        r"IO\.(?:Directory|File)\s*\]\s*::\s*Delete|\.Delete\s*\(|FileSystem\s*\]\s*::\s*Delete(?:Directory|File)", re.I)),
    ("network", ".NET 的网络类", re.compile(
        r"Net\.(?:WebClient|Http\b|HttpWebRequest|WebRequest|FtpWebRequest|Sockets|HttpListener|Mail)|TcpClient|TcpListener"
        r"|UdpClient|\.(?:Download|Upload)(?:File|String|Data)\w*\s*\(", re.I)),
    ("opaque", "动态生成并执行代码", re.compile(
        r"ScriptBlock\s*\]\s*::\s*Create|\.Invoke(?:Script|Command|ReturnAsIs)?\s*\(|ExecutionContext|FromBase64String"
        r"|Reflection\.Assembly|Diagnostics\.Process", re.I)),
)
_CMD_VAR = re.compile(r"%[^%\s\"]+%|%%?~?[A-Za-z0-9_]+|![^!\s\"]+!")
_CMD_REDIR = re.compile(r"(?:>>?|<)\s*(?:&\d|\"[^\"]*\"|[^\s&|()<>]*)")
_AWK_STR = re.compile(r'"(?:\\.|[^"\\])*"')
_AWK_EXEC = re.compile(r'\bsystem\s*\(|\|&?\s*(?:getline|"")|""\s*\|')
_DEV_NET = re.compile(r"^/dev/(?:tcp|udp)/")
_REMOTE_SPEC = re.compile(r"^(?:[a-z]+://|(?![A-Za-z]:[\\/])[^/\\:]+:)")
_EXT = re.compile(r"\.(?:exe|cmd|bat|com|ps1)$")
_VERSIONED = re.compile(r"^(python|pypy|perl|ruby|php|lua|node|pip|bash|zsh|ksh)[0-9][0-9.]*$")
_FILEY = re.compile(r"[/\\]|\.\w+$")


class _Bad(Exception):
    """解析不了：引号或括号不闭合、嵌套太深"""


class _Word(str):
    """一个词。值是去掉引号和转义之后的文本；变量保留 $NAME 原样，命令替换保留原文。"""

    def __new__(cls, text="", dyn=False, split=False, lead=False, quoted=False, glob=False, brace=False,
                proc=False, blk=False, text0=False, subs=()):
        w = super().__new__(cls, text)
        w.dyn = dyn             # 含变量或命令替换，值要到运行时才知道
        w.split = split         # 动态部分不在双引号里：展开后可能变成好几个词，或者多出几个选项
        w.lead = lead           # 以动态部分开头：整个词可能变成一个选项
        w.quoted = quoted       # 用了引号或反斜杠
        w.glob = glob           # 含没加引号的通配符
        w.brace = brace         # 含没加引号的花括号展开
        w.proc = proc           # 进程替换 <(…)
        w.blk = blk             # PowerShell 的 (…) / {…}
        w.text0 = text0         # PowerShell 里以引号开头：是字符串表达式，不是命令名
        w.subs = list(subs)     # 里面的命令替换，已经解析成命令列表
        return w

    @property
    def wild(self):
        """运行时可能变成别的参数，不能按字面判断"""
        return self.split or self.lead


class _WB:
    """拼一个词"""

    def __init__(self):
        self.text, self.mask, self.subs = [], [], []
        self.any = self.dyn = self.split = self.lead = self.quoted = self.proc = self.text0 = False

    def lit(self, s, quoted=False):
        self.text.append(s)
        self.mask.append("\0" * len(s) if quoted else s)
        self.quoted = self.quoted or quoted
        self.any = True

    def var(self, raw, indq, subs=()):
        self.lead = self.lead or not any(self.text)
        self.dyn = self.any = True
        self.split = self.split or not indq
        self.quoted = self.quoted or indq
        self.text.append(raw)
        self.mask.append("\0" * len(raw))
        self.subs.extend(subs)

    def build(self):
        mask = "".join(self.mask)
        return _Word("".join(self.text), dyn=self.dyn, split=self.split, lead=self.lead, quoted=self.quoted,
                     glob=bool(_GLOB.search(mask)), brace=bool(_BRACE.search(mask)), proc=self.proc, text0=self.text0,
                     subs=self.subs)


class _Cmd:
    """一条简单命令"""

    def __init__(self, piped=False):
        self.words = []         # 命令和参数（重定向不在里面，前置的 VAR=值 在里面）
        self.subs = []          # 要递归检查的命令列表：命令替换、进程替换、没加引号的 here-doc 里的替换
        self.redirs = []        # (运算符, 目标)
        self.docs = []          # 喂给标准输入的 here-doc 正文 / here-string
        self.piped = piped      # 标准输入来自管道
        self.pipes_out = False  # 标准输出接到管道
        self.soft = False       # 可能只是算术表达式：严格模式下不按「不认识的程序」拒绝


def _ender(cmds, box):
    """返回「结束当前命令」的函数；box[0] 是正在拼的命令"""
    def end(pipe=False):
        cur = box[0]
        if cur.words or cur.redirs or cur.subs or cur.docs:
            cur.pipes_out = pipe
            cmds.append(cur)
            box[0] = _Cmd(piped=pipe)
        else:
            cur.piped = cur.piped or pipe
    return end


# ───────── POSIX shell（Bash 工具）的拆分和分词 ─────────

class _Posix:
    def __init__(self, s, level=0):
        if level > MAX_DEPTH:
            raise _Bad("命令替换嵌套太深")
        self.s, self.n, self.level = s, len(s), level

    def parse(self, i=0, nested=False):
        """从 i 开始拆命令；nested 时遇到配不上的 ) 就结束。返回 (命令列表, 结束位置)。
        子 shell 的括号和 { } 不单独成层，里面的命令直接排进列表：只要每条都查到就行。"""
        s, n = self.s, self.n
        cmds, pend, depth, box = [], [], 0, [_Cmd()]
        end = _ender(cmds, box)
        while i < n:
            c, cur = s[i], box[0]
            if c in " \t\r":
                i += 1
            elif c == "\n":
                i += 1
                if pend:
                    i, pend = self._heredocs(i, pend), []
                end()
            elif c == "\\" and s[i + 1:i + 2] == "\n":
                i += 2
            elif c == "\\" and s[i + 1:i + 3] == "\r\n":
                i += 3
            elif c == "#":
                j = s.find("\n", i)
                i = n if j < 0 else j
            elif self._in_test(cur) and (c in "<>()" or s[i:i + 2] in ("&&", "||")):     # [[ … ]] 里这些不是 shell 的运算符
                k = 2 if s[i:i + 2] in ("&&", "||") else 1
                cur.words.append(_Word(s[i:i + k]))
                i += k
            elif c == ";":
                i += 1
                while i < n and s[i] in ";&":
                    i += 1
                end()
            elif c == "&":
                if s.startswith("&&", i):
                    i += 2
                    end()
                elif s.startswith("&>", i):
                    i = self._redirect(cur, i, pend)
                else:
                    i += 1
                    end()
            elif c == "|":
                if s.startswith("||", i):
                    i += 2
                    end()
                else:
                    i += 2 if s.startswith("|&", i) else 1
                    end(True)
            elif c == "(":
                depth += 1
                i += 1
                end()
            elif c == ")":
                if nested and depth == 0:
                    end()
                    return cmds, i + 1
                depth = max(0, depth - 1)
                i += 1
                end()
            elif c in "<>" and s[i + 1:i + 2] != "(":
                i = self._redirect(cur, i, pend)
            else:
                w, j = self._word(i)
                if w is None:                       # 不该发生；保证位置往前走
                    i += 1
                elif j < n and s[j] in "<>" and s[j + 1:j + 2] != "(" and w.isdigit() and not w.quoted:
                    i = self._redirect(cur, j, pend)        # 2>file 里的文件描述符
                else:
                    cur.words.append(w)
                    cur.subs.extend(w.subs)
                    i = j
        if nested:
            raise _Bad("括号不闭合")
        end()
        return cmds, i

    @staticmethod
    def _in_test(cur):
        return bool(cur.words) and cur.words[0] == "[[" and not cur.words[0].quoted and "]]" not in cur.words

    def _redirect(self, cur, i, pend):
        s = self.s
        m = _REDIR.match(s, i)
        op, i = m.group(), m.end()
        while i < self.n and s[i] in " \t":
            i += 1
        w, i = self._word(i)
        if w is None:
            raise _Bad("重定向后面缺少目标")
        cur.subs.extend(w.subs)
        if op in ("<<", "<<-"):
            pend.append((cur, str(w), op == "<<-", w.quoted))
        elif op == "<<<":
            cur.docs.append(w)
        else:
            cur.redirs.append((op, w))
        return i

    def _heredocs(self, i, pend):
        """读 here-doc 正文：正文不当命令解析；分界词没加引号时，正文里的命令替换照样会执行，要取出来"""
        s, n = self.s, self.n
        for cur, delim, strip, quoted in pend:
            lines = []
            while i < n:
                j = s.find("\n", i)
                j = n if j < 0 else j
                line, i = s[i:j], min(j + 1, n)
                probe = line.rstrip("\r")
                if (probe.lstrip("\t") if strip else probe) == delim:
                    break
                lines.append(line)
            body = "\n".join(lines)
            subs = [] if quoted else self._subs_in(body)
            cur.subs.extend(subs)
            cur.docs.append(_Word(body, dyn=bool(subs) or (not quoted and "$" in body), quoted=True))
        return i

    def _word(self, i):
        s, n, b = self.s, self.n, _WB()
        while i < n:
            c = s[i]
            if c in " \t\r\n;&|)":
                break
            if c == "(":
                if not b.dyn and _ARRAY.match("".join(b.text)):         # 数组赋值 name=(…)：括号里不是命令
                    j = self._balanced(i)
                    b.var(s[i:j], False, self._subs_in(s[i + 1:j - 1]))
                    i = j
                    continue
                break
            if c in "<>":
                if s[i + 1:i + 2] != "(":
                    break
                cmds, j = self._sub(i + 2)                              # 进程替换
                b.var(s[i:j], False, [cmds])
                b.proc = True
                i = j
            elif c == "'":
                j = s.find("'", i + 1)
                if j < 0:
                    raise _Bad("单引号不闭合")
                b.lit(s[i + 1:j], True)
                i = j + 1
            elif c == '"':
                i = self._dq(i + 1, b)
            elif c == "\\":
                if s[i + 1:i + 2] == "\n":
                    i += 2
                elif s[i + 1:i + 3] == "\r\n":
                    i += 3
                else:
                    b.lit(s[i + 1:i + 2] or "\\", True)
                    i += 2
            elif c == "$" and s[i + 1:i + 2] == "'":
                i = self._ansi(i + 2, b)
            elif c == "$" and s[i + 1:i + 2] == '"':
                i += 1                                                  # $"…" 按普通双引号处理
            elif c == "$":
                i = self._dollar(i, b, False)
            elif c == "`":
                i = self._backtick(i, b, False)
            else:
                b.lit(c)
                i += 1
        return (b.build() if b.any else None), i

    def _dq(self, i, b):
        """双引号里面，i 在开引号之后；返回闭引号之后的位置"""
        s, n = self.s, self.n
        b.quoted = b.any = True
        while i < n:
            c = s[i]
            if c == '"':
                return i + 1
            if c == "\\" and i + 1 < n:
                d = s[i + 1]
                if d in '$`"\\':
                    b.lit(d, True)
                elif d != "\n":
                    b.lit("\\" + d, True)
                i += 2
            elif c == "$":
                i = self._dollar(i, b, True)
            elif c == "`":
                i = self._backtick(i, b, True)
            else:
                b.lit(c, True)
                i += 1
        raise _Bad("双引号不闭合")

    def _dollar(self, i, b, indq):
        s = self.s
        nx = s[i + 1:i + 2]
        if nx == "(":
            if s.startswith("$((", i):
                j = self._arith(i)
                if j > 0:
                    subs = self._subs_in(s[i + 3:j - 2])
                    try:                            # 也可能是「命令替换里套子 shell」，两种都查
                        cmds, j2 = self._sub(i + 2)
                        if j2 == j:
                            for c in cmds:
                                c.soft = True
                            subs.append(cmds)
                    except _Bad:
                        pass
                    b.var(s[i:j], indq, subs)
                    return j
            cmds, j = self._sub(i + 2)
            b.var(s[i:j], indq, [cmds])
            return j
        if nx == "{":
            j = self._brace(i + 1)
            b.var(s[i:j], indq, self._subs_in(s[i + 2:j - 1]))
            return j
        m = _SH_VAR.match(s, i)
        if m:
            b.var(m.group(), indq)
            return m.end()
        b.lit("$", indq)
        return i + 1

    def _sub(self, i):
        self.level += 1
        if self.level > MAX_DEPTH:
            raise _Bad("命令替换嵌套太深")
        try:
            return self.parse(i, True)
        finally:
            self.level -= 1

    def _arith(self, i):
        """$((…)) 的结束位置；不是算术展开返回 -1"""
        s, depth = self.s, 0
        for k in range(i + 1, self.n):
            if s[k] == "(":
                depth += 1
            elif s[k] == ")":
                depth -= 1
                if depth == 0:
                    return k + 1 if s[k - 1] == ")" else -1
        return -1

    def _brace(self, i):
        """${…}：从 { 到配对的 } 之后"""
        s, n, k = self.s, self.n, i + 1
        while k < n:
            c = s[k]
            if c == "\\":
                k += 2
            elif c == "}":
                return k + 1
            elif c == '"':
                k = self._dq(k + 1, _WB())
            elif c == "$" and s[k + 1:k + 2] in ("(", "{"):
                k = self._dollar(k, _WB(), True)
            elif c == "`":
                k = self._backtick(k, _WB(), True)
            else:
                k += 1
        raise _Bad("${ 不闭合")

    def _backtick(self, i, b, indq):
        s, n, k, buf = self.s, self.n, i + 1, []
        while k < n and s[k] != "`":
            if s[k] == "\\" and s[k + 1:k + 2] in ("`", "\\", "$"):
                buf.append(s[k + 1])
                k += 2
            else:
                buf.append(s[k])
                k += 1
        if k >= n:
            raise _Bad("反引号不闭合")
        cmds, _ = _Posix("".join(buf), self.level + 1).parse()
        b.var(s[i:k + 1], indq, [cmds])
        return k + 1

    def _ansi(self, i, b):
        """$'…'：把转义还原成字符（$'\\x72m' 就是 rm）"""
        s, n, out = self.s, self.n, []
        while i < n:
            c = s[i]
            if c == "'":
                b.lit("".join(out), True)
                return i + 1
            if c == "\\" and i + 1 < n:
                if s[i + 1] in _ANSI_SIMPLE:
                    out.append(_ANSI_SIMPLE[s[i + 1]])
                    i += 2
                    continue
                m = _ANSI_NUM.match(s, i + 1)
                if m:
                    if m.group(5):
                        code = ord(m.group(5)) & 0x1f
                    elif m.group(4):
                        code = int(m.group(4), 8)
                    else:
                        code = int(m.group(1) or m.group(2) or m.group(3), 16)
                    out.append(chr(code) if 0 < code < 0x110000 else "?")
                    i = m.end()
                    continue
            out.append(c)
            i += 1
        raise _Bad("$' 不闭合")

    def _balanced(self, i):
        """从 ( 到配对的 ) 之后，跳过引号"""
        s, n, depth, k = self.s, self.n, 0, i
        while k < n:
            c = s[k]
            if c == "\\":
                k += 2
                continue
            if c == "'":
                j = s.find("'", k + 1)
                if j < 0:
                    raise _Bad("单引号不闭合")
                k = j + 1
                continue
            if c == '"':
                k = self._dq(k + 1, _WB())
                continue
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if depth == 0:
                    return k + 1
            k += 1
        raise _Bad("括号不闭合")

    def _subs_in(self, text):
        """一段会被 shell 展开的文本（here-doc 正文、${…}、$((…))、数组）里面的命令替换"""
        if "$" not in text and "`" not in text:
            return []
        p, out, k = _Posix(text, self.level + 1), [], 0
        while k < p.n:
            c = text[k]
            if c == "\\":
                k += 2
            elif c == "$" and text[k + 1:k + 2] in ("(", "{"):
                b = _WB()
                k = p._dollar(k, b, True)
                out.extend(b.subs)
            elif c == "`":
                b = _WB()
                k = p._backtick(k, b, True)
                out.extend(b.subs)
            else:
                k += 1
        return out


# ───────── PowerShell 的拆分和分词 ─────────

class _PS:
    def __init__(self, s):
        self.s, self.n, self.level = s, len(s), 0
        self.code = []          # 引号、注释之外的代码文本（字符串内容换成 ""），给 _PS_CODE 用

    def parse(self, i=0, close=""):
        """close 是要等的右括号（")" 或 "}"），空串表示最外层。(…)、{…} 里的命令解析后挂在所在命令的 subs 上。"""
        s, n = self.s, self.n
        cmds, box = [], [_Cmd()]
        end = _ender(cmds, box)
        while i < n:
            c, cur = s[i], box[0]
            if c in " \t\r":
                self.code.append(" ")
                i += 1
            elif c == "\n":
                self.code.append("\n")
                i += 1
                end()
            elif c == "`" and s[i + 1:i + 2] in ("\n", "\r"):
                i += 3 if s[i + 1:i + 3] == "\r\n" else 2
            elif s.startswith("<#", i):
                j = s.find("#>", i + 2)
                i = n if j < 0 else j + 2
            elif c == "#":
                j = s.find("\n", i)
                i = n if j < 0 else j
            elif c == ";":
                self.code.append(";")
                i += 1
                end()
            elif c == "|":
                both = s.startswith("||", i)
                self.code.append("|")
                i += 2 if both else 1
                end(not both)
            elif c == "&":
                self.code.append("&")
                if s.startswith("&&", i):
                    i += 2
                    end()
                elif not cur.words:                 # 调用运算符
                    cur.words.append(_Word("&"))
                    i += 1
                else:
                    i += 1
                    end()
            elif c in ")}":
                self.code.append(c)
                if close == c:
                    end()
                    return cmds, i + 1
                i += 1
                end()
            elif c in "({" or (c == "@" and s[i + 1:i + 2] in ("(", "{")):
                j = i + (2 if c == "@" else 1)
                opener = s[j - 1]
                self.code.append(s[i:j])
                sub, k = self._nested(j, ")" if opener == "(" else "}")
                expr = opener == "("
                cur.words.append(_Word(s[i:k], dyn=expr, split=expr, lead=expr, blk=True, subs=[sub]))
                cur.subs.append(sub)
                i = k
            elif _PS_REDIR.match(s, i):
                m = _PS_REDIR.match(s, i)
                i = m.end()
                if not m.group(1):
                    while i < n and s[i] in " \t":
                        i += 1
                    w, i = self._word(i)
                    if w is not None:
                        cur.subs.extend(w.subs)
            else:
                w, j = self._word(i)
                if w is None:
                    i += 1
                else:
                    cur.words.append(w)
                    cur.subs.extend(w.subs)
                    i = j
        if close:
            raise _Bad("括号不闭合")
        end()
        return cmds, i

    def _nested(self, i, close):
        self.level += 1
        if self.level > MAX_DEPTH:
            raise _Bad("括号嵌套太深")
        try:
            return self.parse(i, close)
        finally:
            self.level -= 1

    def _word(self, i):
        s, n, b = self.s, self.n, _WB()
        b.text0 = s[i:i + 1] in ("'", '"') or bool(_PS_HERE.match(s, i))
        while i < n:
            c = s[i]
            if c in " \t\r\n;|&(){}":
                break
            if c == "@" and not b.any and _PS_HERE.match(s, i):         # here-string：正文是一整段文本
                m = _PS_HERE.match(s, i)
                q = m.group(1)
                j = s.find("\n" + q + "@", m.end() - 1)
                if j < 0:
                    raise _Bad("here-string 不闭合")
                body = s[m.end():j] if j >= m.end() else ""
                if q == '"' and "$" in body:
                    b.var(body, True, self._subs_in(body))
                else:
                    b.lit(body, True)
                self.code.append('""')
                i = j + 3
            elif c == "'":
                k, out = i + 1, []
                while True:
                    j = s.find("'", k)
                    if j < 0:
                        raise _Bad("单引号不闭合")
                    out.append(s[k:j])
                    if s[j + 1:j + 2] != "'":
                        break
                    out.append("'")                 # '' 表示一个单引号
                    k = j + 2
                b.lit("".join(out), True)
                self.code.append('""')
                i = j + 1
            elif c == '"':
                i = self._dq(i + 1, b)
                self.code.append('""')
            elif c == "`":
                if s[i + 1:i + 2] in ("\n", "\r", ""):
                    i += 3 if s[i + 1:i + 3] == "\r\n" else 2
                else:
                    b.lit(s[i + 1], True)           # r`m 就是 rm
                    self.code.append(s[i + 1])
                    i += 2
            elif c == "$" and s[i + 1:i + 2] == "(":
                self.code.append("$(")
                sub, k = self._nested(i + 2, ")")
                b.var(s[i:k], False, [sub])
                i = k
            elif c == "$" and _PS_VAR.match(s, i):
                m = _PS_VAR.match(s, i)
                b.var(m.group(), False)
                self.code.append(m.group())
                i = m.end()
            elif c == "@" and not b.any and _PS_SPLAT.match(s, i):      # @args：把一组参数摊开传进去
                m = _PS_SPLAT.match(s, i)
                b.var(m.group(), False)
                self.code.append(m.group())
                i = m.end()
            else:
                b.lit(c)
                self.code.append(c)
                i += 1
        return (b.build() if b.any else None), i

    def _dq(self, i, b):
        s, n = self.s, self.n
        b.quoted = b.any = True
        while i < n:
            c = s[i]
            if c == '"':
                if s[i + 1:i + 2] != '"':
                    return i + 1
                b.lit('"', True)                    # "" 表示一个双引号
                i += 2
            elif c == "`" and i + 1 < n:
                b.lit(s[i + 1], True)
                i += 2
            elif c == "$" and s[i + 1:i + 2] == "(":
                self.code.append("$(")
                sub, k = self._nested(i + 2, ")")
                b.var(s[i:k], True, [sub])
                i = k
            elif c == "$" and _PS_VAR.match(s, i):
                m = _PS_VAR.match(s, i)
                b.var(m.group(), True)
                i = m.end()
            else:
                b.lit(c, True)
                i += 1
        raise _Bad("双引号不闭合")

    def _subs_in(self, text):
        """双引号 here-string 里的 $(…)"""
        out, k = [], text.find("$(")
        while k >= 0:
            p = _PS(text)
            p.level = self.level
            sub, j = p._nested(k + 2, ")")
            self.code.extend(p.code)
            out.append(sub)
            k = text.find("$(", j)
        return out


# ───────── cmd.exe 的拆分和分词 ─────────

def _parse_cmd(s):
    """& && | || 和括号分隔命令，双引号成组，^ 转义，%VAR% / !VAR! 是变量"""
    cmds, box, i, n = [], [_Cmd()], 0, len(s)
    finish = _ender(cmds, box)
    wb = [_WB()]

    def flush():
        if wb[0].any:
            box[0].words.append(wb[0].build())
        wb[0] = _WB()

    def end(pipe=False):
        flush()
        finish(pipe)

    while i < n:
        c, b = s[i], wb[0]
        if c in " \t\r":
            flush()
            i += 1
        elif c in "\n()":
            end()
            i += 1
        elif c == "&":
            end()
            i += 2 if s.startswith("&&", i) else 1
        elif c == "|":
            both = s.startswith("||", i)
            end(not both)
            i += 2 if both else 1
        elif c in "<>":
            if "".join(b.text).isdigit() and not b.quoted:      # 2> 里的文件描述符
                wb[0] = _WB()
            flush()
            i = _CMD_REDIR.match(s, i).end()
        elif c == '"':
            j = s.find('"', i + 1)
            j = n if j < 0 else j               # cmd 不计较引号闭不闭合
            seg = s[i + 1:j]
            if _CMD_VAR.search(seg):
                b.var(seg, True)
            else:
                b.lit(seg, True)
            b.any = b.quoted = True
            i = j + 1
        elif c == "^" and i + 1 < n:
            b.lit(s[i + 1], True)
            i += 2
        elif c in "%!" and _CMD_VAR.match(s, i):
            m = _CMD_VAR.match(s, i)
            b.var(m.group(), False)
            i = m.end()
        else:
            b.lit(c)
            i += 1
    end()
    return cmds


def _dialect(shell):
    return "powershell" if str(shell or "").lower() == "powershell" else "posix"


def _parse(text, dialect):
    """返回 (命令列表, PowerShell 引号之外的代码文本)；解析不了抛 _Bad"""
    if dialect == "powershell":
        p = _PS(text)
        return p.parse()[0], "".join(p.code)
    if dialect == "cmd":
        return _parse_cmd(text), ""
    return _Posix(text).parse()[0], ""


# ───────── 判断 ─────────

def _norm(word):
    """命令名规范化：去掉路径、.exe 之类的后缀和版本号，不分大小写"""
    t = str(word).strip().replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].lower()
    t = _EXT.sub("", t)
    m = _VERSIONED.match(t)
    t = m.group(1) if m else t
    return {"nodejs": "node", "python3": "python", "pip3": "pip"}.get(t, t)


def _abbr(opt, full, least):
    """opt 是不是长选项 full 的缩写（GNU 和 git 都接受不产生歧义的前缀）"""
    opt = str(opt).split("=", 1)[0]
    return len(opt) >= least and full.startswith(opt)


def _tail(word, start, text=None):
    """一个词从 start 开始的后半段，动态标记照旧（赋值的值、-c key=value 的 value）"""
    rest = str(word)[start:] if text is None else text
    dyn = word.dyn and bool(re.search(r"[$`%!]", rest))
    return _Word(rest, dyn=dyn, split=dyn and word.split, lead=dyn and rest[:1] in ("$", "`", "%", "!"), quoted=word.quoted)


def _dynamic(text):
    """占位：这个参数的值来自检查器看不到的输入（xargs、find -exec 的 {}）"""
    return _Word(str(text), dyn=True, split=True, lead=True)


_St = collections.namedtuple("_St", "dialect depth piped pipes_out docs appended soft")


class _Guard:
    def __init__(self, workspace=(), extra_deny=(), strict=False):
        self.workspace = tuple(str(w) for w in (workspace or ()) if w)
        self.extra = frozenset(_norm(x) for x in (extra_deny or ()) if x)
        self.strict = bool(strict)

    def deny(self, rule, what):
        tail = ""
        if rule == "delete" and self.workspace:
            tail = "可以操作的目录：" + "、".join(self.workspace) + "。"
        return Verdict("deny", rule, f"命令被拒绝（{what}）。{_HOW[rule]}{tail}")

    def sub(self, st, dialect=None, **kw):
        return st._replace(depth=st.depth + 1, dialect=dialect or st.dialect, **kw)

    # ── 脚本、命令列表、一条命令 ──

    def script(self, text, st):
        """把一段文本当成整段脚本：再拆再查。st 是这段脚本所在的层"""
        if st.depth > MAX_DEPTH:
            return self.deny("opaque", f"命令一层套一层，超过了检查器剥开的上限 {MAX_DEPTH} 层")
        try:
            cmds, code = _parse(text, st.dialect)
        except _Bad as ex:
            return self.deny("opaque", f"解析不了：{ex}")
        for rule, what, rx in _PS_CODE if code else ():
            if rx.search(code):
                return self.deny(rule, what)
        return self.cmds(cmds, st)

    def cmds(self, cmds, st):
        for c in cmds:
            v = self.cmd(c, st)
            if v:
                return v
        return None

    def cmd(self, c, st):
        if st.depth > MAX_DEPTH:
            return self.deny("opaque", f"命令一层套一层，超过了检查器剥开的上限 {MAX_DEPTH} 层")
        for sub in c.subs:
            v = self.cmds(sub, self.sub(st, piped=False, pipes_out=False, docs=(), appended=False))
            if v:
                return v
        for _, target in c.redirs:
            if _DEV_NET.match(target):
                return self.deny("network", "重定向到 /dev/tcp 这类网络设备")
        st = st._replace(piped=c.piped, pipes_out=c.pipes_out, docs=tuple(c.docs), soft=c.soft)
        words = list(c.words)
        if st.dialect == "powershell":
            return self.ps_stmt(words, st)
        if st.dialect == "cmd":
            return self.cmd_stmt(words, st)
        return self.sh_stmt(words, st)

    def sh_stmt(self, words, st):
        """POSIX 的一条简单命令：去掉保留字和前置赋值，剩下的按「程序 + 参数」判断"""
        while words:
            w, t = words[0], str(words[0])
            if not w.quoted and not w.dyn:
                if t in _SH_LEAD:
                    words = words[1:]
                    continue
                if t == "function":
                    words = words[2:]
                    continue
                if t in _SH_SKIP:
                    return None
            m = _ASSIGN.match(t)
            if not m:
                break
            v = self.assign(m.group(1), _tail(w, m.end()), st)
            if v:
                return v
            words = words[1:]
        return self.argv(words, st)

    def assign(self, name, val, st):
        """给环境变量赋值：有些变量的值会被后面的程序当成命令执行"""
        up = name.upper()
        if up in _ENV_CMD:
            if val.dyn:
                return self.deny("opaque", f"环境变量 {name} 的值会被当成命令执行，而它是变量拼出来的")
            return self.script(str(val), self.sub(st, "posix", piped=False, docs=(), appended=False))
        if up in _ENV_OPAQUE or up.startswith("GIT_CONFIG"):
            return self.deny("opaque", f"环境变量 {name} 会让后面的程序加载检查器看不到的代码或配置")
        if up == "HUSKY_SKIP_HOOKS" or (up == "HUSKY" and str(val) == "0"):
            return self.deny("history", f"环境变量 {name} 用来跳过提交钩子")
        return None

    def argv(self, words, st):
        """一条「程序 + 参数」"""
        if not words:
            return None
        if st.depth > MAX_DEPTH:
            return self.deny("opaque", f"命令一层套一层，超过了检查器剥开的上限 {MAX_DEPTH} 层")
        w0, args = words[0], words[1:]
        if w0.proc or w0.dyn:
            return self.deny("opaque", "命令名的位置是变量或命令替换")
        if st.dialect == "posix" and (w0.glob or w0.brace):
            return self.deny("opaque", "命令名里有通配符或花括号展开")
        name = _norm(w0)
        if st.dialect == "powershell":
            name = _PS_ALIAS.get(name, name)
        if not name:
            return None
        if name in self.extra:
            return self.deny("extra", name)
        if name in _ALWAYS:
            rule, what = _ALWAYS[name]
            return self.deny(rule, f"{what}：{name}")
        handler = _HANDLERS.get(name)
        if handler:
            return getattr(self, handler)(name, args, st, w0)
        if name not in _KNOWN and name not in _PKG:
            v = self.suffix(args, st)
            if v:
                return v
        if self.strict and not st.soft and name not in _KNOWN:
            return self.deny("unknown", f"不认识的程序 {name}")
        return None

    def suffix(self, args, st):
        """不认识的程序可能是个包装：参数里从敏感程序名开始的一段（至少带一个参数），当成一条命令再查"""
        for i, a in enumerate(args[:-1]):
            if a.dyn or str(a).startswith("-"):
                continue
            n = _norm(a)
            if n in _SCAN or n in self.extra:
                v = self.argv(args[i:], self.sub(st))
                if v:
                    return v
        return None

    def inner(self, rest, st, what):
        """包装命令剥完之后剩下的部分"""
        if not rest:
            return self.deny("opaque", f"{what}要执行的命令来自检查器看不到的输入") if st.appended else None
        return self.argv(rest, self.sub(st))

    def as_script(self, words, st, what, dialect="posix", **kw):
        """把几个词拼起来当脚本查（sh -c、cmd /c、watch 这类）；词里有变量就看不透"""
        if any(w.wild for w in words):
            return self.deny("opaque", f"{what}的内容是变量拼出来的")
        kw.setdefault("appended", False)
        return self.script(" ".join(str(w) for w in words), self.sub(st, dialect, piped=False, pipes_out=False, docs=(), **kw))

    # ── 删除 ──

    def h_rm(self, name, args, st, w0):
        if st.appended:
            return self.deny("delete", "把一批看不到的文件名交给 rm")
        recursive, operands, plain = False, [], False
        for a in args:
            t = str(a)
            if a.wild:
                return self.deny("delete", "rm 的参数是变量或命令替换，看不出要删什么")
            if plain or not t.startswith("-") or t == "-":
                operands.append(a)
            elif t == "--":
                plain = True
            elif t.startswith("--"):
                recursive = recursive or _abbr(t, "--recursive", 3) or _abbr(t, "--no-preserve-root", 5)
            else:
                recursive = recursive or "r" in t or "R" in t
        if recursive:
            return self.deny("delete", "rm 带递归选项")
        if any(o.glob for o in operands):
            return self.deny("delete", "rm 带通配符")
        return None

    def h_del(self, name, args, st, w0):
        for a in args:
            if a.wild or str(a).lower() == "/s" or re.search(r"[*?]", str(a)):
                return self.deny("delete", f"{name} 带 /s、通配符或变量")
        return self.deny("delete", f"把一批看不到的文件名交给 {name}") if st.appended else None

    def h_rd(self, name, args, st, w0):
        if any(str(a).lower() == "/s" or a.wild for a in args):
            return self.deny("delete", f"{name} /s 递归删除目录")
        return None

    def h_ps_rm(self, name, args, st, w0):
        if _norm(w0) == "rm" and str(w0).lower().endswith(".exe"):
            return self.h_rm(name, args, st, w0)
        if st.piped or st.appended:
            return self.deny("delete", "把管道里传来的一批路径交给 Remove-Item")
        for a in args:
            low = str(a).lower()
            if low.startswith("-") and not a.lead:
                p = low.split(":", 1)[0]
                if _abbr(p, "-recurse", 2) or re.fullmatch(r"-[rfv]*r[rfv]*", p):
                    return self.deny("delete", "Remove-Item 带递归参数")
                if _abbr(p, "-include", 2) or _abbr(p, "-exclude", 3) or _abbr(p, "-filter", 3):
                    return self.deny("delete", "Remove-Item 按模式批量删除")
            elif low == "/s":
                return self.deny("delete", "带 /s 递归删除")
            elif a.dyn or a.blk:
                return self.deny("delete", "Remove-Item 的路径是变量或表达式，看不出要删什么")
            elif re.search(r"[*?]", low):
                return self.deny("delete", "Remove-Item 带通配符")
        return None

    def h_find(self, name, args, st, w0):
        for i, a in enumerate(args):
            t = str(a)
            if a.wild:
                return self.deny("opaque", "find 的参数是变量，可能展开成 -delete 或 -exec")
            if t == "-delete":
                return self.deny("delete", "find -delete 批量删除")
            if t in ("-execdir", "-ok", "-okdir"):
                return self.deny("delete", f"find {t} 对一批文件逐个执行命令")
            if t == "-exec":
                inner = []
                for x in args[i + 1:]:
                    if str(x) in (";", "+"):
                        break
                    inner.append(_dynamic(x) if "{}" in x else x)
                v = self.inner(inner, st._replace(appended=True, piped=False, docs=()), "find -exec ")
                if v:
                    return v
        return None

    def h_fd(self, name, args, st, w0):
        for i, a in enumerate(args):
            if str(a) in ("-x", "--exec", "-X", "--exec-batch"):
                return self.inner([_dynamic(x) if "{" in x else x for x in args[i + 1:]],
                                  st._replace(appended=True, piped=False, docs=()), f"{name} --exec ")
        return None

    def h_dd(self, name, args, st, w0):
        if any(str(a).lower().startswith("of=") or a.wild for a in args):
            return self.deny("delete", "dd of= 直接覆盖目标")
        return None

    def h_truncate(self, name, args, st, w0):
        size = ""
        for i, a in enumerate(args):
            t = str(a)
            if t in ("-s", "--size") and i + 1 < len(args):
                size = str(args[i + 1])
            elif t.startswith("--size="):
                size = t[7:]
            elif t.startswith("-s") and len(t) > 2:
                size = t[2:]
        return None if size.startswith("+") else self.deny("delete", "truncate 截掉文件内容")

    def h_tar(self, name, args, st, w0):
        for a in args:
            t = str(a)
            if t == "-I" or t.startswith(("--to-command", "--checkpoint-action", "--use-compress-program", "--rsh-command",
                                          "--info-script", "--new-volume-script")):
                return self.deny("opaque", f"{name} 的 {t.split('=', 1)[0]} 会执行另一个程序")
            if t.startswith("--remove-files"):
                return self.deny("delete", f"{name} --remove-files 打包后删除原文件")
        return None

    def h_robocopy(self, name, args, st, w0):
        if any(str(a).lower() in ("/mir", "/purge") for a in args):
            return self.deny("delete", "robocopy /MIR、/PURGE 会删掉目标里多出来的文件")
        return None

    def h_rsync(self, name, args, st, w0):
        for a in args:
            t = str(a)
            if t.startswith(("--del", "--remove-source-files")):
                return self.deny("delete", f"rsync {t} 会批量删除文件")
            if t in ("-e", "--rsh") or t.startswith(("--rsh=", "--rsync-path")) or (not t.startswith("-") and _REMOTE_SPEC.match(t)):
                return self.deny("network", "rsync 带远端地址")
            if a.wild:
                return self.deny("opaque", "rsync 的参数是变量，看不出是不是远端地址")
        return None

    # ── 远端、网络 ──

    def h_gh(self, name, args, st, w0):
        if [str(a) for a in args] in (["--version"], ["version"]):
            return None
        return self.deny("remote", "gh 直接操作代码托管平台")

    def h_certutil(self, name, args, st, w0):
        if any(str(a).lower().lstrip("-/") in ("urlcache", "verifyctl") for a in args):
            return self.deny("network", "certutil -urlcache 下载文件")
        return None

    def h_openssl(self, name, args, st, w0):
        low = [str(a).lower() for a in args]
        if low[:1] and low[0] in ("s_client", "s_server", "s_time"):
            return self.deny("network", f"openssl {low[0]} 建立网络连接")
        if low[:1] and low[0] in ("enc", "base64") and ("-d" in low or "-a" in low) and st.pipes_out:
            return self.deny("opaque", "解码出来的内容直接交给下一个命令")
        return None

    def h_decode(self, name, args, st, w0):
        def decodes(t):
            if t.startswith("--"):
                return _abbr(t, "--decode", 3)
            return t.startswith("-") and bool(re.search(r"r" if name == "xxd" else r"[dD]", t))
        if st.pipes_out and (name == "uudecode" or any(decodes(str(a)) for a in args)):
            return self.deny("opaque", f"{name} 解码出来的内容直接交给下一个命令")
        return None

    # ── git ──

    def h_git(self, name, args, st, w0):
        i = 0
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild:
                return self.deny("opaque", "git 子命令之前的参数是变量")
            if not t.startswith("-"):
                break
            if t in ("-c", "--config-env"):
                if i + 1 < len(args):
                    v = self.git_kv(args[i + 1], st)
                    if v:
                        return v
                i += 2
            elif t.startswith("--config-env="):
                v = self.git_kv(_tail(a, 13), st)
                if v:
                    return v
                i += 1
            else:
                i += 2 if t in _GIT_TAKES else 1
        if i >= len(args):
            return self.deny("opaque", "git 的子命令来自检查器看不到的输入") if st.appended else None
        sub_w, rest = args[i], args[i + 1:]
        if sub_w.dyn or sub_w.glob or sub_w.brace:
            return self.deny("opaque", "git 的子命令是变量或展开出来的")
        sub = str(sub_w).lower()
        texts = [str(a) for a in rest]
        plain = [a for a in rest if not str(a).startswith("-")]
        first = str(plain[0]).lower() if plain else ""
        for t in texts:
            if t.startswith(("--upload-pack", "--receive-pack", "--exec=", "--extcmd", "--open-files-in-pager")) or \
                    (sub == "grep" and t.startswith("-O")):
                return self.deny("opaque", f"git {sub} 的 {t.split('=', 1)[0]} 会执行另一个程序")
        if sub in ("push", "send-email"):
            return self.deny("remote", f"git {sub} 把提交发到远端")
        if sub == "svn" and "dcommit" in [str(a).lower() for a in plain]:
            return self.deny("remote", "git svn dcommit 把提交发到远端")
        if sub == "remote":
            if plain and plain[0].wild:
                return self.deny("opaque", "git remote 的操作是变量")
            if first in ("add", "set-url", "remove", "rm", "rename"):
                return self.deny("remote", f"git remote {first} 修改远端地址")
            return None
        if sub == "config":
            return self.git_config(rest, st)
        if sub in ("rebase", "filter-branch", "filter-repo", "checkout", "switch", "worktree", "prune"):
            return self.deny("history", f"git {sub} 会改写历史、切换分支或另建工作区")
        if sub in ("commit", "merge", "am", "pull") and any(_abbr(t, "--no-verify", 9) for t in texts):
            return self.deny("history", f"git {sub} --no-verify 跳过提交钩子")
        if sub == "commit":
            return self.git_commit(rest)
        if sub in ("reset", "clean", "gc", "update-ref", "reflog") and any(a.wild for a in rest):
            return self.deny("opaque", f"git {sub} 的参数是变量，看不出带了什么选项")
        if sub == "reset" and any(_abbr(t, "--hard", 4) for t in texts):
            return self.deny("history", "git reset --hard 丢弃提交和未提交的改动")
        if sub == "clean":
            return self.git_clean(texts)
        if sub == "gc" and any(t.startswith("--p") and _abbr(t, "--prune", 3) for t in texts):
            return self.deny("history", "git gc --prune 清掉还能找回的提交")
        if sub == "update-ref" and any(t == "-d" or t == "--stdin" or _abbr(t, "--delete", 4) for t in texts):
            return self.deny("history", "git update-ref 删除引用")
        if sub == "reflog" and first in ("expire", "delete"):
            return self.deny("history", f"git reflog {first} 清掉还能找回的提交")
        if sub == "symbolic-ref" and (len(plain) >= 2 or any(t in ("-d", "--delete") for t in texts)):
            return self.deny("history", "git symbolic-ref 改写 HEAD，相当于切换分支")
        if sub == "rm":
            flags = "".join(t[1:] for t in texts if t.startswith("-") and not t.startswith("--"))
            if "r" in flags and ("f" in flags or any(_abbr(t, "--force", 4) for t in texts)):
                return self.deny("delete", "git rm -rf 递归删除并丢弃未提交的改动")
        if sub == "submodule" and "foreach" in [str(a).lower() for a in plain]:
            k = [str(a).lower() for a in rest].index("foreach")
            return self.as_script([a for a in rest[k + 1:] if not str(a).startswith("--")], st, "git submodule foreach ")
        if sub == "bisect" and first == "run":
            return self.inner(rest[rest.index(plain[0]) + 1:], st, "git bisect run ")
        return None

    def git_kv(self, kv, st):
        """-c key=value"""
        if kv.wild:
            return self.deny("opaque", "git -c 的配置项是变量")
        key, eq, _ = str(kv).partition("=")
        return self.git_key(key, _tail(kv, len(key) + 1) if eq else None, st)

    def git_key(self, key, val, st):
        key = key.lower()
        if key == "core.hookspath":
            return self.deny("history", "改 core.hooksPath 会让提交钩子失效")
        if key.startswith(("remote.", "url.")):
            return self.deny("remote", f"配置项 {key} 改的是远端地址")
        if key.startswith("alias."):
            return self.deny("opaque", "git 别名背后是什么命令，检查器看不到")
        if key == "include.path" or key.startswith("includeif."):
            return self.deny("opaque", "引入另一份 git 配置，里面有什么检查器看不到")
        if _GIT_EXEC_KEY.match(key) and val is not None:
            if val.dyn:
                return self.deny("opaque", f"配置项 {key} 的值会被当成命令执行，而它是变量拼出来的")
            return self.script(str(val), self.sub(st, "posix", piped=False, docs=(), appended=False))
        return None

    def git_config(self, rest, st):
        texts = [str(a) for a in rest]
        if any(t in ("--get", "--get-all", "--get-regexp", "--get-urlmatch", "-l", "--list") for t in texts):
            return None
        plain, skip = [], False
        for a in rest:
            t = str(a)
            if skip:
                skip = False
            elif t in ("-f", "--file", "--blob", "--type", "--default"):
                skip = True
            elif not t.startswith("-"):
                plain.append(a)
        if plain and str(plain[0]).lower() in ("get", "list"):
            return None
        if plain and str(plain[0]).lower() in ("set", "unset", "edit", "rename-section", "remove-section"):
            plain = plain[1:]
        if not plain:
            return None
        if plain[0].wild:
            return self.deny("opaque", "git config 的配置项是变量")
        return self.git_key(str(plain[0]), plain[1] if len(plain) > 1 else None, st)

    def git_commit(self, rest):
        i = 0
        while i < len(rest):
            a, t = rest[i], str(rest[i])
            if t == "--":
                break
            if t.startswith("--"):
                i += 2 if t in _GIT_COMMIT_TAKES else 1
                continue
            if t.startswith("-") and len(t) > 1 and not a.lead:      # 短选项可以合写：-nm、-anm
                for k in range(1, len(t)):
                    ch = t[k]
                    if ch in "$`":
                        return self.deny("opaque", "git commit 的选项是变量拼出来的")
                    if ch == "n":
                        return self.deny("history", "git commit -n 跳过提交钩子")
                    if ch in "mFCct":               # 带值：值是这个词剩下的部分，没有剩下的就是下一个词
                        i += 1 if k == len(t) - 1 else 0
                        break
                    if ch in "Su":
                        break
                i += 1
                continue
            if a.wild:
                return self.deny("opaque", "git commit 的参数是变量，可能展开成 --no-verify")
            i += 1
        return None

    def git_clean(self, texts):
        dry = False
        for t in texts:
            if t.startswith("--"):
                if _abbr(t, "--force", 3):
                    return self.deny("delete", "git clean --force 删掉没有纳入版本管理的文件")
                dry = dry or _abbr(t, "--dry-run", 4) or t == "--help"
            elif t.startswith("-"):
                if re.search(r"[fxXd]", t):
                    return self.deny("delete", f"git clean {t} 删掉没有纳入版本管理的文件")
                dry = dry or "n" in t or "h" in t
        return None if dry else self.deny("delete", "git clean 删掉没有纳入版本管理的文件")

    # ── 包装命令 ──

    def h_wrap(self, name, args, st, w0):
        takes, npos = _WRAP[name]
        if name == "command" and args and str(args[0]) in ("-v", "-V"):
            return None                             # 只是查一个命令在不在
        i = 0
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild or not t.startswith("-") or t == "-":
                break
            if t == "--":
                i += 1
                break
            i += 2 if t in takes else 1
        return self.inner(args[i + npos:], st, f"{name} ")

    def h_env(self, name, args, st, w0):
        i = 0
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild:
                break
            if t in ("-S", "--split-string"):
                return self.as_script(args[i + 1:], st, "env -S ")
            if t.startswith("--split-string=") or (t.startswith("-S") and len(t) > 2):
                return self.as_script([_tail(a, t.index("=") + 1 if t.startswith("--") else 2)] + list(args[i + 1:]), st, "env -S ")
            if t in ("-u", "--unset", "-C", "--chdir"):
                i += 2
            elif t == "--":
                i += 1
                break
            elif t.startswith("-"):
                i += 1
            elif _ASSIGN.match(t):
                m = _ASSIGN.match(t)
                v = self.assign(m.group(1), _tail(a, m.end()), st)
                if v:
                    return v
                i += 1
            else:
                break
        return self.inner(args[i:], st, "env ")

    def h_export(self, name, args, st, w0):
        for a in args:
            m = _ASSIGN.match(str(a))
            v = self.assign(m.group(1), _tail(a, m.end()), st) if m else None
            if v:
                return v
        return None

    def h_xargs(self, name, args, st, w0):
        i, repl = 0, None
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild or not t.startswith("-") or t == "-":
                break
            if t == "--":
                i += 1
                break
            if t == "-I":
                repl = str(args[i + 1]) if i + 1 < len(args) else None
                i += 2
            elif t.startswith("-I") or (t.startswith("-i") and len(t) > 2):
                repl = t[2:]
                i += 1
            elif t == "-i" or t.startswith("--replace"):
                repl = t.partition("=")[2] or "{}"
                i += 1
            else:
                i += 2 if t in ("-n", "-P", "-L", "-s", "-d", "-E", "-a", "--max-args", "--max-procs", "--max-lines",
                                "--max-chars", "--delimiter", "--eof", "--arg-file", "--process-slot-var") else 1
        rest = [_dynamic(x) if repl and repl in x else x for x in args[i:]]
        if not rest:
            return None                             # 不带命令时 xargs 只是 echo
        return self.argv(rest, self.sub(st, appended=True, piped=False, docs=()))

    def h_parallel(self, name, args, st, w0):
        texts = [str(a) for a in args]
        cut = min([texts.index(m) for m in (":::", "::::", ":::+") if m in texts] or [len(args)])
        rest = [a for a in args[:cut] if not str(a).startswith("-")]
        return self.as_script(rest, st, "parallel ", appended=True) if rest else None

    def h_npx(self, name, args, st, w0):
        i = 0
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild or not t.startswith("-"):
                break
            if t == "--":
                i += 1
                break
            if t in ("-c", "--call"):
                return self.as_script(args[i + 1:i + 2], st, f"{name} -c ")
            i += 2 if t in ("-p", "--package") else 1
        rest = list(args[i:])
        if rest and not rest[0].dyn:                # 包名@版本 → 包名
            rest[0] = _Word(re.sub(r"(?<=.)@[^/@]*$", "", str(rest[0])))
        return self.inner(rest, st, f"{name} ")

    def h_pm(self, name, args, st, w0):
        """npm / pnpm / yarn：exec、dlx 后面跟的是要运行的程序，其余子命令不管"""
        i = 0
        while i < len(args) and str(args[i]).startswith("-"):
            i += 1
        if i < len(args) and str(args[i]).lower() in ("exec", "x", "dlx"):
            return self.h_npx(f"{name} {args[i]}", args[i + 1:], st, w0)
        return None

    def h_dash_c(self, name, args, st, w0):
        """su / script / runuser：-c 后面是一段脚本"""
        for i, a in enumerate(args):
            t = str(a)
            if t.startswith(("--command=", "--session-command=")):
                return self.as_script([_tail(a, t.index("=") + 1)], st, f"{name} -c ")
            if t in ("--command", "--session-command") or (re.fullmatch(r"-[A-Za-z]*c", t) and not a.dyn):
                return self.as_script(args[i + 1:i + 2], st, f"{name} -c ")
        return None

    def h_flock(self, name, args, st, w0):
        i = 0
        while i < len(args) and str(args[i]).startswith("-") and not args[i].wild:
            i += 2 if str(args[i]) in ("-w", "-E", "--timeout", "--conflict-exit-code") else 1
        rest = args[i + 1:]                         # 跳过锁文件
        if rest and str(rest[0]) in ("-c", "--command"):
            return self.as_script(rest[1:2], st, "flock -c ")
        return self.inner(rest, st, "flock ")

    def h_watch(self, name, args, st, w0):
        i = 0
        while i < len(args) and str(args[i]).startswith("-") and not args[i].wild:
            i += 2 if str(args[i]) in ("-n", "--interval") else 1
        return self.as_script(args[i:], st, "watch ") if args[i:] else None

    def h_trap(self, name, args, st, w0):
        plain = [a for a in args if not str(a).startswith("-") or str(a) == "-"]
        if not plain or str(plain[0]) in ("-", ""):
            return None
        return self.as_script(plain[:1], st, "trap ")

    def h_alias(self, name, args, st, w0):
        for a in args:
            _, eq, body = str(a).partition("=")
            v = self.as_script([_tail(a, 0, body)], st, "别名") if eq else None
            if v:
                return v
        return None

    # ── shell、解释器 ──

    def h_sh(self, name, args, st, w0):
        has_c = from_stdin = False
        i = 0
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild:
                return self.deny("opaque", f"{name} 的参数是变量，看不出要执行什么")
            if t == "--":
                i += 1
                break
            if t in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
                i += 2
            elif t.startswith("--"):
                i += 1
            elif t[:1] in "-+" and len(t) > 1:
                has_c = has_c or (t[0] == "-" and "c" in t)
                from_stdin = from_stdin or (t[0] == "-" and "s" in t)
                i += 1
            else:
                break
        rest = args[i:]
        if has_c:
            if not rest:
                return self.deny("opaque", f"{name} -c 的脚本来自检查器看不到的输入") if st.appended else None
            return self.as_script(rest[:1], st, f"{name} -c ")
        if rest and not from_stdin:                 # 运行脚本文件
            if rest[0].proc or rest[0].dyn:
                return self.deny("opaque", f"{name} 要执行的脚本来自进程替换或变量")
            return self.deny("unknown", f"{name} 执行脚本文件") if self.strict else None
        for d in st.docs:                           # 脚本从 here-doc / here-string 喂进来
            v = self.script(str(d), self.sub(st, "posix", piped=False, pipes_out=False, docs=(), appended=False))
            if v:
                return v
        if not st.docs and (st.piped or st.appended):
            return self.deny("opaque", f"把管道里的内容交给 {name} 执行")
        return None

    def h_cmd(self, name, args, st, w0):
        for i, a in enumerate(args):
            m = re.match(r"^/{1,2}[ckr](.*)$", str(a), re.I | re.S)
            if m and not a.dyn:
                tail = ([_tail(a, 0, m.group(1))] if m.group(1) else []) + list(args[i + 1:])
                if not tail:
                    return self.deny("opaque", "cmd /c 的命令来自检查器看不到的输入") if st.appended else None
                if any(x.dyn for x in tail):
                    return self.deny("opaque", "cmd /c 后面的内容里有变量")
                return self.script(" ".join(str(x) for x in tail), self.sub(st, "cmd", piped=False, pipes_out=False, docs=()))
            if not str(a).startswith("/"):
                break
        if st.piped or st.docs or st.appended:
            return self.deny("opaque", "把管道里的内容交给 cmd 执行")
        return None

    def h_pwsh(self, name, args, st, w0):
        fed = st.piped or st.docs or st.appended
        i = 0
        while i < len(args):
            a, t = args[i], str(args[i]).lower()
            if a.wild:
                return self.deny("opaque", f"{name} 的参数是变量，看不出要执行什么")
            if not (t.startswith("-") and len(t) > 1) and not re.fullmatch(r"/[a-z]+", t):
                break                               # 第一个位置参数：Windows PowerShell 当命令、pwsh 当脚本文件，都按命令查
            p = t[1:]
            if p in ("ec", "ea") or "encodedcommand".startswith(p) or p.startswith("encodeda"):
                return self.deny("opaque", f"{name} -EncodedCommand 的内容是编码过的")
            if "command".startswith(p):
                i += 1
                break
            if "file".startswith(p):
                return self.deny("unknown", f"{name} 执行脚本文件") if self.strict else None
            takes = p in ("ep", "ex", "wd", "w", "o", "v") or (len(p) >= 2 and any(x.startswith(p) for x in (
                "executionpolicy", "windowstyle", "inputformat", "outputformat", "configurationname", "configurationfile",
                "workingdirectory", "version", "psconsolefile", "settingsfile", "custompipename")))
            i += 2 if takes else 1
        tail = args[i:]
        if not tail or [str(x) for x in tail] == ["-"]:
            return self.deny("opaque", f"把管道里的内容交给 {name} 执行") if fed else None
        if any(x.dyn for x in tail):
            return self.deny("opaque", f"{name} 要执行的内容里有变量")
        return self.as_script(tail, st, f"{name} -Command ", "powershell")

    def h_interp(self, name, args, st, w0):
        letters, takes, longs, cluster = _INTERP[name]
        what = f"{name} 的单行代码，检查器看不到它会做什么"
        if name == "deno" and args and str(args[0]).lower() == "eval":
            return self.deny("opaque", what)
        i, positional = 0, False
        while i < len(args):
            a, t = args[i], str(args[i])
            if a.wild and not (not a.split and _FILEY.search(t)):
                return self.deny("opaque", f"{name} 的参数是变量，可能展开成单行代码")
            if t == "--":
                positional = True
                break
            if t.startswith("--"):
                if t.split("=", 1)[0] in longs:
                    return self.deny("opaque", what)
                i += 2 if t in _LONG_TAKES else 1
            elif t.startswith("-") and len(t) > 1:
                for k in range(1, len(t)):
                    ch = t[k]
                    if ch in letters:
                        return self.deny("opaque", what)
                    if ch == "m" and name in ("python", "pypy", "py"):         # -m 模块：后面的参数归模块
                        mod = t[k + 1:] or (str(args[i + 1]) if i + 1 < len(args) else "")
                        if mod.lower() in ("http.server", "simplehttpserver", "smtpd"):
                            return self.deny("network", f"{name} -m {mod} 开监听")
                        return None
                    if ch in takes:                 # 自己带值：值没写在一起、下一个词又不像选项时，跳过下一个词
                        if k == len(t) - 1 and i + 1 < len(args) and not str(args[i + 1]).startswith("-"):
                            i += 1
                        break
                    if not cluster:
                        break
                i += 1
            elif t == "-":
                break
            elif _FILEY.search(t):                  # 脚本文件：后面的参数归脚本
                return None
            else:                                   # 不像文件名：可能是前一个选项的值，接着往后看
                positional = True
                i += 1
        if not positional and (st.piped or st.docs or st.appended):
            return self.deny("opaque", f"把管道或 here-doc 里的代码交给 {name} 执行")
        return None

    def h_awk(self, name, args, st, w0):
        progs, from_file, i = [], False, 0
        while i < len(args):
            t = str(args[i])
            if t == "--":
                i += 1
                break
            if t in ("-f", "--file", "-i", "--include", "-l", "--load"):
                from_file = True
                i += 2
            elif t in ("-e", "--source"):
                progs.extend(args[i + 1:i + 2])
                i += 2
            elif t in ("-F", "-v", "--field-separator", "--assign"):
                i += 2
            elif t.startswith("-") and len(t) > 1:
                i += 1
            else:
                break
        if not from_file and not progs:
            progs.extend(args[i:i + 1])
        for p in progs:
            if p.wild:
                return self.deny("opaque", f"{name} 的程序是变量")
            if _AWK_EXEC.search(_AWK_STR.sub('""', str(p))):
                return self.deny("opaque", f"{name} 程序里调用了外部命令")
        return None

    # ── PowerShell、cmd 的语句 ──

    def ps_stmt(self, words, st):
        """PowerShell 的一条语句：分清调用运算符、点引入、赋值、表达式，剩下的按「命令 + 参数」判断"""
        if not words:
            return None
        w0, t0 = words[0], str(words[0])
        if not w0.text0 and not w0.dyn:
            if t0 == "&":
                rest = words[1:]
                if not rest or (rest[0].blk and not rest[0].dyn):
                    return None                     # & { … }：块里的命令已经查过
                if rest[0].dyn:
                    return self.deny("opaque", "调用运算符 & 后面是变量或表达式")
                return self.argv(rest, st)
            if t0 == "." and len(words) > 1:
                return self.deny("opaque", "点引入（. 文件）会在当前会话里执行一个文件的内容")
        if w0.dyn and not w0.blk:                   # 赋值：右边可能是一条命令
            m = _PS_ASSIGN.match(t0)
            op = _PS_OP.match(str(words[1])) if len(words) > 1 else None
            var, rhs = None, None
            if m:
                var, rhs = m.group(1), ([_tail(w0, 0, m.group(2))] if m.group(2) else []) + words[1:]
            elif op:
                var, rhs = t0, ([_tail(words[1], 0, op.group(1))] if op.group(1) else []) + words[2:]
            if var is not None:
                if var.lower().startswith("$env:") and len(rhs) == 1:
                    v = self.assign(var[5:], rhs[0], st)
                    if v:
                        return v
                return self.ps_stmt(rhs, st)
        if w0.dyn or w0.text0 or w0.blk or t0[:1] in "[@-+!" or t0[:1].isdigit():
            return None                             # 表达式，不是在调用命令；里面的 (…) 已经查过
        low = t0.lower()
        if low == "return":
            return self.ps_stmt(words[1:], st)
        if low in _PS_KEYWORDS and not (low == "foreach" and st.piped):
            return None
        return self.argv(words, st)

    def h_ps_foreach(self, name, args, st, w0):
        if any(str(a).lower() == "delete" for a in args):
            return self.deny("delete", "对管道里的每个对象调用 Delete")
        return None

    def h_new_object(self, name, args, st, w0):
        text = " ".join(str(a) for a in args)
        if _PS_CODE[1][2].search(text):
            return self.deny("network", "创建 .NET 的网络对象")
        if re.search(r"(?i)(?:^|\s)-com", text) or _PS_CODE[2][2].search(text):
            return self.deny("opaque", "创建能执行任意程序的对象")
        return None

    def cmd_stmt(self, words, st):
        """cmd.exe 的一条命令"""
        if st.depth > MAX_DEPTH:
            return self.deny("opaque", f"命令一层套一层，超过了检查器剥开的上限 {MAX_DEPTH} 层")
        while words and str(words[0]).startswith("@") and not words[0].dyn:
            words = ([_tail(words[0], 1)] if len(words[0]) > 1 else []) + words[1:]
        if not words:
            return None
        if words[0].dyn:
            return self.deny("opaque", "cmd 里命令名的位置是变量")
        name, args = _norm(words[0]), words[1:]
        low = [str(a).lower() for a in args]
        if name in ("rem", "else") or name.startswith("::"):
            return None
        if name == "for":
            if "/f" in low:
                return self.deny("opaque", "cmd 的 for /f 会执行或读取检查器看不到的内容")
            return self.cmd_stmt(args[low.index("do") + 1:], st) if "do" in low else None
        if name == "if":
            for i, a in enumerate(args):
                if _norm(a) in _HANDLERS or _norm(a) in _ALWAYS:
                    v = self.cmd_stmt(args[i:], self.sub(st))
                    if v:
                        return v
            return None
        if name in ("call", "start"):
            rest = list(args)
            while rest and (str(rest[0]).startswith("/") or (name == "start" and rest[0].quoted)):
                rest = rest[1:]
            return self.cmd_stmt(rest, self.sub(st))
        if name == "forfiles":
            for i, t in enumerate(low):
                if t == "/c":
                    return self.as_script(args[i + 1:i + 2], st, "forfiles /c ", "cmd", appended=True)
            return None
        return self.argv(words, st)


# 程序名 → 处理它的方法
_HANDLERS = {}
for _names, _method in (
    ("rm", "h_rm"), ("del erase", "h_del"), ("rd rmdir", "h_rd"), ("remove-item", "h_ps_rm"), ("find", "h_find"),
    ("fd fdfind", "h_fd"), ("dd", "h_dd"), ("truncate", "h_truncate"), ("tar bsdtar gtar", "h_tar"),
    ("robocopy", "h_robocopy"), ("rsync", "h_rsync"), ("gh", "h_gh"), ("certutil", "h_certutil"),
    ("openssl", "h_openssl"), ("base64 base32 basenc xxd uudecode", "h_decode"), ("git", "h_git"),
    (" ".join(_WRAP), "h_wrap"), ("env", "h_env"), ("export declare typeset local readonly", "h_export"),
    ("xargs", "h_xargs"), ("parallel", "h_parallel"), ("npx bunx pnpx", "h_npx"), ("npm pnpm yarn", "h_pm"),
    ("su script runuser", "h_dash_c"), ("flock", "h_flock"), ("watch", "h_watch"), ("trap", "h_trap"),
    ("alias", "h_alias"), ("sh bash zsh dash ksh ash mksh fish", "h_sh"), ("cmd", "h_cmd"),
    ("powershell pwsh", "h_pwsh"), (" ".join(_INTERP), "h_interp"), ("awk gawk mawk nawk", "h_awk"),
    ("foreach-object", "h_ps_foreach"), ("new-object", "h_new_object"),
):
    for _n in _names.split():
        _HANDLERS[_n] = _method


# ───────── 对外的函数 ─────────

def analyze(command, *, shell="posix", workspace=(), extra_deny=(), strict=False):
    """判断一条命令。shell："posix"（Bash 工具）或 "powershell"（PowerShell 工具），其它值按 posix。
    workspace：允许操作的目录，现在只用在提示文字里。extra_deny：追加禁止的程序名。strict：不认识的程序一律拒绝。
    返回 Verdict(decision, rule, reason)；decision 为 "pass" 只表示检查器没有意见，不代表命令一定能执行。"""
    guard = _Guard(workspace, extra_deny, strict)
    try:
        if not isinstance(command, str):
            return guard.deny("opaque", "命令不是文本")
        if len(command) > MAX_LEN:
            return guard.deny("opaque", f"命令超过 {MAX_LEN} 个字符，检查器不再解析")
        return guard.script(command, _St(_dialect(shell), 0, False, False, (), False, False)) or PASS
    except RecursionError:
        return guard.deny("opaque", "命令嵌套太深")
    except Exception as ex:             # 检查器自己出错也不能放行
        return guard.deny("opaque", f"检查器内部出错（{type(ex).__name__}）")


def _parsed(command, shell):
    if not isinstance(command, str) or len(command) > MAX_LEN:
        return None
    try:
        return _parse(command, _dialect(shell))[0]
    except (_Bad, RecursionError):
        return None


def split_commands(command, shell="posix"):
    """按 ; && || | & 和换行拆成一条条简单命令并分词，每条是词的列表（引号和转义已去掉，重定向不在里面，
    前置的 VAR=值 在里面，here-doc 正文不算命令）。命令替换保留原文，里面的命令用 inner_commands() 取。
    解析不了（引号不闭合等）返回 None。"""
    cmds = _parsed(command, shell)
    return None if cmds is None else [[str(w) for w in c.words] for c in cmds if c.words]


def inner_commands(command, shell="posix"):
    """命令替换、进程替换（PowerShell 是括号和脚本块）里面的命令，各层都取出来；解析不了返回 None"""
    cmds = _parsed(command, shell)
    if cmds is None:
        return None
    out = []

    def walk(level):
        for c in level:
            for sub in c.subs:
                out.extend([str(w) for w in x.words] for x in sub if x.words)
                walk(sub)
    walk(cmds)
    return out


def _safe(task_id):
    return re.sub(r"[^\w-]", "_", str(task_id)) or "task"


def log_path(task_id, data_dir):
    return os.path.join(data_dir, DIR_NAME, _safe(task_id) + ".denied.jsonl")


def _quote(path):
    """路径写进钩子命令串：Windows 上换成正斜杠，整体加双引号（钩子命令由 bash / Git Bash 执行）"""
    p = str(path).replace("\\", "/") if os.name == "nt" else str(path)
    return '"' + re.sub(r'([\\"$`])', r"\\\1", p) + '"'


def settings_file(task_id, data_dir, python_exe):
    """写一份只含本钩子的设置文件（data_dir/cmdguard/<task_id>.json），返回路径。钩子对所有工具触发。"""
    folder = os.path.join(data_dir, DIR_NAME)
    os.makedirs(folder, exist_ok=True)
    command = " ".join([_quote(python_exe), "-X", "utf8", _quote(os.path.abspath(__file__)),
                        "--log", _quote(log_path(task_id, data_dir))])
    hook = {"type": "command", "command": command, "shell": "bash", "timeout": HOOK_TIMEOUT, "onFailure": "block"}
    path = os.path.join(folder, _safe(task_id) + ".json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]}}, f, ensure_ascii=False, indent=2)
    return path


def collect(task_id, data_dir):
    """这个任务被拒绝的记录：[{time, rule, command, reason}]；读不到返回空列表"""
    out = []
    try:
        with open(log_path(task_id, data_dir), encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict):
                    out.append(rec)
    except OSError:
        return []
    return out


def _record(path, verdict, command):
    """追加一条拒绝记录；记不上不影响拒绝本身"""
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        rec = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "rule": verdict.rule,
               "command": command[:LOG_CMD_LEN], "reason": verdict.reason}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _say(stream, text):
    """原因写到标准错误，固定用 UTF-8（Windows 控制台的默认编码会把中文写坏）"""
    try:
        raw = getattr(stream, "buffer", None)
        if raw is not None:
            raw.write((text + "\n").encode("utf-8"))
            raw.flush()
        else:
            stream.write(text + "\n")
    except Exception:
        pass


def _options(argv):
    opts = {"log": "", "strict": False, "deny": [], "workspace": []}
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--strict":
            opts["strict"] = True
            i += 1
        elif a in ("--log", "--deny", "--workspace") and i + 1 < len(argv):
            if a == "--log":
                opts["log"] = argv[i + 1]
            else:
                opts[a[2:]].append(argv[i + 1])
            i += 2
        else:
            raise ValueError(f"不认识的参数：{a}")
    return opts


def main(argv=None, stdin=None, stderr=None):
    """PreToolUse 钩子入口。返回退出码：0 = 没有意见，2 = 拒绝（原因在标准错误里）。
    参数：--log 文件（拒绝日志，不给就看环境变量 CSM_CMDGUARD_LOG，都没有就不记）、--strict、--deny 程序名、--workspace 目录。
    标准输入不是合法 JSON、检查过程出任何异常，都按拒绝处理。"""
    err = sys.stderr if stderr is None else stderr
    try:
        opts = _options(list(sys.argv[1:] if argv is None else argv))
        src = sys.stdin if stdin is None else stdin
        raw = getattr(src, "buffer", src).read()
        call = json.loads(raw.decode("utf-8-sig") if isinstance(raw, bytes) else raw)
        if not isinstance(call, dict):
            raise ValueError("调用信息不是 JSON 对象")
        tool_input = call.get("tool_input")
        command = tool_input.get("command") if isinstance(tool_input, dict) else None
        if not isinstance(command, str):
            return 0                    # 这个工具调用不带命令，不归检查器管
        shell = "powershell" if "powershell" in str(call.get("tool_name") or "").lower() else "posix"
        verdict = analyze(command, shell=shell, workspace=tuple(opts["workspace"]), extra_deny=tuple(opts["deny"]),
                          strict=opts["strict"])
        if verdict.decision != "deny":
            return 0
        _record(opts["log"] or os.environ.get(LOG_ENV) or "", verdict, command)
        _say(err, verdict.reason)
        return 2
    except Exception as ex:
        _say(err, f"命令检查器出错，这次调用按拒绝处理（{type(ex).__name__}）。请在结论里写明这一情况。")
        return 2


if __name__ == "__main__":
    sys.exit(main())
