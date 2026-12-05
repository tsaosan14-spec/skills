# chaoxing-course-downloader

批量下载超星学习通（chaoxing / 泛雅 / mooc2-ans）网页版课程「资料」区的全部文件，按 `课程名/原文件夹层级/文件名` 还原本地目录。

支持文件夹递归下钻、断点续传、扩展名/体积筛选、`--dry-run` 预览清单。

## 为什么它值得存在

学习通返回的文件信息是坏的，直接下会静默出错：

| 问题 | 后果 | 处理 |
|---|---|---|
| `filename*` 是裸 UTF-8 字节（不符 RFC） | 文件名乱码 | `repair_filename()` |
| 平台截断文件名到 35 字符 | `.pptx` → `.pp`，扩展名筛选漏掉 | `repair_truncated_ext()` |
| 服务端存的是「截断名+补回扩展名」 | CDN 返回 `xxx.p.pptx` | `cleanup_double_ext()` |
| 有条目只有 `objectId` 没有 `id` | 走错接口拿不到原件 | 双路径兜底 |
| `objectId="..."` 里有 `Id="` | 顺序正则被抢先匹配，拿到 32 位 hash | 解析成属性字典再按键取 |
| CDN 跳转缺 `Referer` | 403 | 脚本内置，勿删 |

## 快速开始

```bash
python -m pip install requests pycryptodome
python scripts/selftest.py                    # 48 项断言，离线

export CHAOXING_PASSWORD='你的密码'
python scripts/chaoxing_downloader.py login --phone 13800000000
unset CHAOXING_PASSWORD

python scripts/chaoxing_downloader.py courses
python scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --dry-run
python scripts/chaoxing_downloader.py download --course 数据结构 --out ./学习通资料 --ext ppt,pptx
```

会话缓存到 `~/.workbuddy/cache/chaoxing/session.json`，有效期通常数天，**另外两个学习通 skill 共用这份缓存**。

## 常用参数

| 参数 | 作用 |
|---|---|
| `--course` | 纯数字=课程序号（精确）；否则按课名模糊匹配 |
| `--out` | 输出根目录，默认 `./学习通资料` |
| `--ext` | 只下这些扩展名，逗号分隔不带点 |
| `--max-size-mb` | 超过体积的跳过 |
| `--dry-run` | 只列清单不下载 |
| `--delay` | 请求间隔，默认 0.3s，别调小 |
| `--debug` | 原始响应落到 `~/.workbuddy/cache/chaoxing/debug/` |

## 登录走不通时

验证码、双因子、SSO 学校 → 浏览器登录 chaoxing.com → F12 → 复制完整 Cookie → `--cookie "..."`。Cookie 里必须含 `_uid`。

## 文件

```
scripts/chaoxing_downloader.py   主脚本（登录/课程/列表/下载/诊断）
scripts/selftest.py              48 项离线自检
references/api-notes.md          接口细节、加密算法、双路径原理
```

完整工作流、硬约束、排错表见 [`SKILL.md`](SKILL.md)。改脚本前先读 `references/api-notes.md`。
