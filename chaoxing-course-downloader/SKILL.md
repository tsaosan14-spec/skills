---
name: chaoxing-course-downloader
description: 批量下载超星学习通（chaoxing / 泛雅 / mooc2-ans）网页版课程「资料」区的全部文件，并按课程名与原文件夹层级整理成本地目录。当用户提出「下载学习通课程资料」「把超星课件全部下载下来」「备份学习通讲义/PPT/PDF」「批量导出泛雅课程文件」「学习通资料一键下载」「课程资料整理成文件夹」等需求时使用。支持手机号+密码登录（AES 加密）、文件夹递归下钻、dataId 与 objectid 双下载路径互为兜底、断点续传。
agent_created: true
---

# 学习通课程资料批量下载

把学习通网页版每门课「资料」标签里的文件，递归下载到本地，按 `课程名/原文件夹层级/文件名` 还原目录结构。

## 前置检查（首次使用必做）

```bash
# 1. 依赖（缺失时脚本会打印确切的 pip 命令）
python -m pip install requests pycryptodome

# 2. 离线自检：48 项断言，验证加密/解析/文件名修复
python <skill_dir>/scripts/selftest.py
```

自检必须全部 PASS 再往下走。任何 FAIL 都代表下载会静默出错。

## 标准工作流

### 第 1 步：确认账号信息

向用户获取**学习通登录手机号**和**密码**。密码只能经环境变量或 stdin 传入：

```bash
export CHAOXING_PASSWORD='用户密码'
python <skill_dir>/scripts/chaoxing_downloader.py login --phone 13800000000
```

- **绝不要**加 `--interactive`：Windows 下 getpass 绕过 stdin 直读控制台，会让 Agent 无限挂起。
- **绝不要**把密码回显在对话里或写进文件。拿到密码后只用一次，用完从环境变量清掉。

会话（Cookie）会缓存到 `~/.workbuddy/cache/chaoxing/session.json`，有效期通常数天，后续命令自动复用，无需重复登录。

### 第 2 步：确认课程范围

```bash
python <skill_dir>/scripts/chaoxing_downloader.py courses
```

输出每门课的 `courseid / clazzid / cpi`。把课程名念给用户确认要下载哪几门。

`--course` 两种写法：**纯数字 = 课程序号**（精确，优先当序号）；否则按课名模糊匹配，
可能命中多门。课名相近时（如「计算机组成原理」和「计算机组成原理（班级 7651）」）
**必须让用户确认选哪门**，不要凭猜。

### 第 3 步：干跑看清单

```bash
python <skill_dir>/scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --dry-run
```

`--dry-run` 只列文件不下载。把文件数和预计体积报给用户，确认后再正式跑。这一步能提前发现"资料区为空"或"课程选错"。

### 第 4 步：正式下载

```bash
# 单门课
python <skill_dir>/scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料

# 全部课程
python <skill_dir>/scripts/chaoxing_downloader.py download --out ./学习通资料

# 只要 100MB 以内的讲义
python <skill_dir>/scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --max-size-mb 100

# 只要 PPT（用户常说「只要课件/只要PPT」）
python <skill_dir>/scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --ext ppt,pptx

# 只要 PDF 教材
python <skill_dir>/scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --ext pdf
```

`--ext` 逗号分隔，大小写不敏感，不带点。**用户说了「只要某类文件」时一定要加**，
否则会把教材 PDF、软件工具 zip 一起下下来白占空间。

已存在的文件会跳过，中断后重跑即可续传，不必加 `--force`。

### 第 5 步：交付

下载完成后：
1. 读脚本生成的 `_下载报告.json`，统计成功/跳过/失败数量。
2. 用 `present_files` 把输出目录展示给用户。
3. 若有失败条目，把原因归类后如实告知（见下方排错表），不要含糊带过。

## 硬约束

| 约束 | 说明 |
|---|---|
| 不做交互输入 | Agent 环境下 `--interactive` 必挂死。密码走环境变量或 `--password-stdin` |
| 下载须带 Referer | `downloadData` 跳转到 `d0.cldisk.com` 后，缺 `Referer: https://pan-yz.chaoxing.com/` 会 403。脚本已内置，改造时勿删 |
| 双路径兜底 | 同一条目有两个 id 属性：`id`（走 `downloadData` 拿原件）和 `objectId`（走 `ananas/status` 拿 pdf）。前者失败自动退后者。文件夹的 `objectId` 恒为空，只能靠 `id` 下钻 |
| 别用顺序正则抓 id | `objectId="..."` 里的 `Id="` 会被 `id="([^"]*)"` 抢先匹配，导致拿到 32 位 hash。必须解析成属性字典再按键取，见 `_parse_tag_attrs()` |
| 文件名要修复 | CDN 的 `filename*` 是裸 UTF-8 字节（不符 RFC），按 latin-1 解出来是乱码，需反向还原。`repair_filename()` 已处理 |
| 超长名会被截断 | 平台把 `dataName` 截到 **35 字符**，`.pptx` 会被砍成 `.pp` / `.p`。`repair_truncated_ext()` 补全，否则扩展名筛选会漏、文件打不开 |
| 服务端有双重扩展名 | 服务器存的文件名本身就是「截断名 + 补回的扩展名」，CDN 会返回 `xxx.p.pptx`。`cleanup_double_ext()` 清理 |
| 控制请求频率 | 默认 `--delay 0.3`。批量大时不要调小，学习通有频控 |
| 用途边界 | 仅下载用户本人有权限访问的课程资料，用于个人学习备份。不绕过权限、不破解、不分享传播 |

## 排错

| 现象 | 原因 | 处理 |
|---|---|---|
| `用户名或密码错误` | 密码不对 | 确认用的是学习通密码，不是学校统一认证密码 |
| `双因子验证` | 账号开了短信/扫码二次验证 | 让用户去网页端关闭，或改用 `--cookie` 手动粘 Cookie |
| `触发风控/验证码` | 短时间多次登录 | 用手机 App 正常登录一次解除，或改 `--cookie` |
| `登录成功但没拿到 _uid` | 学校机构号缺失 | 加 `--fid <学校编号>`；或改 `--cookie` |
| `课程列表为空` | 登录态失效 / 账号无课 | 重跑 `login`；`--debug` 看原始响应 |
| `资料区为空` | 老师没上传，或未开放下载权限 | 正常现象，如实告知用户 |
| `[跳过] …（教师未开放下载）` | 条目 `isdown=0` | 正常，这是老师的设置，不是 bug |
| 根目录只有文件夹、没文件 | 资料按章节分了子目录 | 正常，递归会自动下钻 |
| `解析到 0 条` | 平台改版，HTML 结构变了 | 跑 `probe` 子命令 dump 原始 HTML，对照调整 `PARSERS` 正则 |
| `403 被拒` | Referer 或权限问题 | 确认 `CDN_REFERER` 未被改；个别文件本身不开放下载 |
| `返回的是网页不是文件` | 无下载权限，服务端返回提示页 | 该文件跳过，计入报告 |

调试时统一加 `--debug`，原始响应会落到 `~/.workbuddy/cache/chaoxing/debug/`。

### 平台改版怎么改

脚本把易变的东西收在两个地方，改版时只动这两处：

- `Endpoints` 类：所有 URL。接口域名或路径变了改这里。
- `PARSERS` 字典：资料列表 HTML 的正则。条目属性名变了改这里。

改完先跑 `selftest.py`，再跑 `probe` 验证真实响应。

## 备用登录：粘贴 Cookie

账号密码走不通时（验证码、双因子、SSO 学校）：

1. 浏览器登录 chaoxing.com
2. F12 → Network → 任一请求 → 复制完整 Cookie
3. 传给任意子命令：

```bash
python <skill_dir>/scripts/chaoxing_downloader.py courses --cookie "粘贴的Cookie字符串"
```

Cookie 里必须含 `_uid`，它是所有业务接口的 `ut` 参数来源。

## 文件说明

```
scripts/chaoxing_downloader.py   主脚本（登录/课程/列表/下载/诊断）
scripts/selftest.py              离线自检，48 项断言，不联网不需要账号
references/api-notes.md          接口细节：参数含义、加密算法、双路径原理
```

接口层面的细节（为什么这么传参、字段从哪来）见 `references/api-notes.md`。只做常规下载时不必读它。
