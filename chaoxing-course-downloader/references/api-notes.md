# 学习通接口备忘

本文件记录脚本依赖的接口细节。只在需要改脚本、或排查"为什么解析不到"时读。

所有结论均经过实测验证，验证方式标注在每节末尾。

---

## 1. 登录

### 加密算法

学习通前端把手机号和密码用同一套算法加密后再提交。算法硬编码在
`https://passport2-static.chaoxing.com/js/fanya/login.js` 的 `encryptByAES()` 里：

```javascript
function encryptByAES(message, key) {
    let CBCOptions = {
        iv: CryptoJS.enc.Utf8.parse(key),
        mode: CryptoJS.mode.CBC,
        padding: CryptoJS.pad.Pkcs7
    };
    let aeskey = CryptoJS.enc.Utf8.parse(key);
    let secretData = CryptoJS.enc.Utf8.parse(message);
    let encrypted = CryptoJS.AES.encrypt(secretData, aeskey, CBCOptions);
    return CryptoJS.enc.Base64.stringify(encrypted.ciphertext);
}
```

要点：AES-128-CBC、PKCS7、**IV 等于 KEY**、输出 Base64。
密钥由 `loginByPhoneAndPwdSubmit()` 传入，明文固定值：

```
u2oh6Vu^HWe4_AES
```

**只加密一次**。网上部分文章提到"三次加密"，那个说法对应的是别的入口
（邮箱登录 / 换绑），手机号密码登录只有一层。

Python 等价实现见 `chaoxing_downloader.py` 的 `_aes_encrypt()`。

> 验证：用官方 `crypto-js.min.js` 在 Node 22 里跑同一函数，三组测试向量
> 与 Python 输出逐字节一致；再用 `openssl enc -aes-128-cbc` 独立复算，结果相同。

### 提交参数

`POST https://passport2.chaoxing.com/fanyalogin`

| 参数 | 取值 | 说明 |
|---|---|---|
| `fid` | `-1` | 机构号。手机号账号用 `-1`；部分学校需真实编号 |
| `uname` | `encrypt(手机号)` | 加密后的手机号 |
| `password` | `encrypt(密码)` | 加密后的密码 |
| `refer` | `https%3A%2F%2Fi.chaoxing.com` | **URL 编码过**，照抄 |
| `t` | `true` | 决定前端是否加密，必须带 true |
| `forbidotherlogin` | `0` | |
| `validate` | 空 | |
| `doubleFactorLogin` | `0` | |
| `independentId` | `0` | |
| `independentNameId` | `0` | |

上面这些默认值不是猜的，是登录页 `<input type="hidden">` 的真实 `value`。

提交前应先 GET 一次登录页拿初始 Cookie（`JSESSIONID` 等），否则可能被判异常流量。

### 响应

```json
{
  "status": true,
  "msg": "...",
  "msg2": "人类可读的失败原因",
  "url": "登录成功后跳转地址",
  "containTwoFactorLogin": false,
  "twoFactorLoginPCUrl": "",
  "weakpwd": false,
  "uid": "..."
}
```

判断顺序：
1. `containTwoFactorLogin == true` → 要二次验证，脚本无法自动完成
2. `status` 为真 → 成功
3. `weakpwd == true` → 弱密码被强制改密
4. 否则失败，读 `msg2`

成功后服务端 `Set-Cookie` 下发 `_uid`，这就是后续所有接口的 `ut` 参数。

> 验证：用错误密码实测，服务端返回「用户名或密码错误」。
> 这说明加密与参数格式均被正确解析——否则会先报参数/解密错误，走不到密码比对。

---

## 2. 课程列表

`GET https://mooc1-api.chaoxing.com/mycourse/backclazzdata?view=json&rss=1&ut=<_uid>`

返回 JSON：

```json
{"channelList": [{"content": {"course": {"data": [
  {"courseid": 123456, "clazzid": 789012, "cpi": 345678,
   "name": "数据结构", "teacherfactor": "张三", "...": "..."}
]}}}]}
```

`courseid` / `clazzid` / `cpi` 三个参数后续接口都要用，缺一不可。

HTML 兜底接口：`GET https://mooc2-ans.chaoxing.com/mooc2-ans/visit/courselistdata`
用 `courseid=...&clazzid=...&cpi=...` 形式的链接正则提取。

---

## 3. 资料列表

`GET https://mooc2-ans.chaoxing.com/mooc2-ans/coursedata/stu-datalist`

参数：`courseid` `clazzid` `cpi` `ut` `page` `size`。下钻子文件夹加 `dataId`。

返回**服务端渲染的 HTML**（不是 JSON）。

### 条目结构（2026-11 实测）

每条资料是一个 `<ul class="dataBody_td">`：

```html
<ul tabindex="0" role="option" class="dataBody_td" vcount="2"
    dataName="第10章Linux C编程.pptx" type="pptx" id="1316176933"
    isdown="1" isOpen="0" loadurl=""
    objectId="f4acc8967b489417b5f8e2a063a7a46f" url="" source="1"
    order="1316176933" t="0">
```

| 属性 | 含义 |
|---|---|
| `dataName` | 文件 / 文件夹名 |
| `type` | `afolder` = 文件夹；其余为文件类型（`pptx` / `pdf` / `docx` …） |
| `id` | 数字 ID → 下载时作 `dataId` |
| `objectId` | 32 位 hex → ananas 接口用；**文件夹此字段恒为空** |
| `isdown` | `1` 允许下载；`0` 教师已关闭下载权限 |

### 页面级参数

页面顶部有一批 `<input type="hidden">`，下面几个有用：

| id | 含义 |
|---|---|
| `enc` | 当前目录的 enc（根页面里是课程级） |
| `dataId` | 当前目录 ID，根目录为 `0` |
| `courseId` / `classId` / `cpi` | 回填请求参数 |
| `downpath` | 下载域名前缀 |
| `datalistSize` / `totalPage` | 条目数与总页数 |

### 下钻

只需带 `dataId=<文件夹的 id>`。实测带不带 `enc` 结果完全相同；为兼容其他学校，
脚本会把根页面的 `enc` 一路传下去。

### 解析陷阱（两个都实际踩过）

**陷阱一：`objectId` 会抢走 `id`。**
用 `id="([^"]*)"` 这种顺序正则时，`objectId="f4acc..."` 里的 `Id="` 会先被匹配上，
`data_id` 变成 32 位 hash，`downloadData` 必然失败。
必须先把标签解析成属性字典，再按键取 `id` / `objectid`。见 `_parse_tag_attrs()`。

**陷阱二：不能用 `re.split()` 切条目。**
分隔符含 `dataid=` 时会把属性名一起切掉，导致下一条目的 `dataname` / `datatype`
错位挂到上一条上（表现为所有文件都叫第一个文件的名字）。

### 兼容通道

其他学校或旧版本可能用 `<div dataid="..." dataname="..." datatype="1">`，或
`downLoadData('id','enc','name',type)` 的写法。解析器保留了这些兼容通道，
主通道（`dataBody_td`）优先，命中后按 id 去重。

---

## 4. 下载

### 路径一：dataId → downloadData（优先，拿原件）

```
GET https://mooc1.chaoxing.com/coursedata/downloadData
    ?dataId=<dataId>&classId=<clazzid>&cpi=<cpi>&courseId=<courseid>&ut=<_uid>
```

四个参数缺一不可。返回 302，跳转到 `d0.cldisk.com` 直链。

**必须带请求头**：

```
Referer: https://pan-yz.chaoxing.com/
```

缺了会 403。

### 路径二：objectid → ananas（兜底，拿 PDF）

```
GET https://mooc1.chaoxing.com/ananas/status/<objectid>
```

**必须带请求头**：

```
Referer: https://mooc1.chaoxing.com/ananas/modules/video/index.html?v=2024-1128-1842
```

返回 JSON，关键字段：

```json
{"filename": "课件.pdf", "pdf": "https://.../xxx.pdf", "..." : "..."}
```

`pdf` 就是真实下载地址，直接 GET 即可。`filename` 可作为落盘名。

### 两条路径的关系

`id` 和 `objectId` 是**同一条目的两个属性**，不是两种条目：

- `id` → `downloadData`，拿原始文件（PPT / Word / PDF 原件）
- `objectId` → `ananas/status`，拿服务端转好的 PDF

脚本按 `dataId` → `objectid` 顺序尝试，前者失败自动退到后者。

注意：**文件夹的 `objectId` 恒为空**，下钻只能靠 `id`。

实测 22 个文件（pptx / docx / c / h / iso / zip）全部走 `dataId` 路径成功，
ananas 路径在纯资料区场景下未触发，作为兜底保留。

---

## 5. 文件名编码

CDN 返回的 `Content-Disposition` 形如：

```
attachment; filename*=<裸 UTF-8 字节>
```

注意它**不符合 RFC 5987**：既没有 `UTF-8''` 前缀，也没有百分号编码，而是直接把
UTF-8 字节塞进了 header。`requests` 按 latin-1 解码，拿到的是乱码。

修复方式（`repair_filename()`）：

```python
raw.encode('latin-1').decode('utf-8')
```

同时也要兼容标准形式 `filename*=UTF-8''%E8%AF%BE...`，用 `unquote` 处理。

优先级：响应头 → ananas 返回的 `filename` → 列表里的 `dataname`。

### 超长文件名被截断（2026-11 实测）

平台把 `dataName` 截断到 **35 个字符**。`.pptx`（5 字符）因此会被砍掉尾巴：

| 原始长度 | 截断后 | 说明 |
|---|---|---|
| 38 字符 `xxx.pptx` | `xxx.p` | 少 3 字符 |
| 37 字符 `xxx.pptx` | `xxx.pp` | 少 2 字符 |

两个真实例子（「计算机组成原理」课件）：

```
(3)Computing_method_and_ALU V14.0.p    ← 原本 ...V14.0.pptx (38)
(8)Principles of IO System V14.0.pp    ← 原本 ...V14.0.pptx (37)
```

**不修的后果有两个**：按 `.pptx` 筛会漏掉这两个文件；就算下下来，扩展名也是坏的，
双击打不开。

`repair_truncated_ext()` 处理：长度 ≥ 30 且以 `.p` / `.pp` 结尾时补成 `.pptx`
（`.p` 补 `ptx`、`.pp` 补 `tx`，正好还原）。这两种扩展名在课件场景不存在，不会误伤。

### 服务端的双重扩展名

更麻烦的是：服务器上存的文件名本身就带着这个残缺后缀，再拼上系统补的扩展名。
所以 `Content-Disposition` 返回的是：

```
attachment;filename=(3)Computing_method_and_ALU V14.0.p.pptx
```

`cleanup_double_ext()` 把它收敛成 `...V14.0.pptx`。注意只处理 `.p` / `.pp`
后接 Office 扩展名的情况，`a.doc.docx` 这类真实存在的双后缀不会被误合。

---

## 6. 其他

- 所有业务接口的 `ut` 参数 = Cookie 里的 `_uid`
- 请求频控存在，默认 0.3s 间隔，不要调太小
- `t` 参数有时是毫秒时间戳，有时是 `true`，按接口区分（登录用 `true`）
- 会话缓存：`~/.workbuddy/cache/chaoxing/session.json`
- 调试 dump：`~/.workbuddy/cache/chaoxing/debug/`（加 `--debug` 才写）

---

## 7. 验证记录

### 离线验证（无需账号）

| 项目 | 方式 | 结果 |
|---|---|---|
| AES 加密算法 | 官方 crypto-js 在 Node 22 运行 + openssl 独立复算 + 三组向量 | 逐字节一致 |
| 登录参数 | 从登录页 HTML 提取隐藏域真实 value | 已对齐 |
| HTML 解析 | 四种条目形态 + 48 项断言 | 全部通过 |
| 文件名修复 | RFC5987 / 裸 UTF-8 乱码 / 纯 ASCII 三种 | 全部通过 |

### 真实账号端到端验证（2026-11-10）

用真实账号走完整链路，逐环节确认：

| 环节 | 结果 |
|---|---|
| 登录 | 成功，拿到 `_uid`，Cookie 正常缓存 |
| 课程列表 | 50 门课全部解析，中文课程名正确，重名班级能区分 |
| 资料列表 | 「Linux系统与应用」递归出 8 个章节目录 + 22 个文件，层级完整 |
| 下载 | 20 个文件成功、0 失败、14.5 秒；2 个大文件按大小上限跳过 |
| 文件完整性 | pptx / docx 校验为有效 ZIP 且内含 ppt/、word/ 目录；.c/.h 为正常源码文本 |
| 权限控制 | `isdown=0` 的文件正确识别并跳过 |

这一步同时修正了两个真实 bug：课程接口的 `clazzid` 在 `channel.key` 而非
`course.data`；资料区的真实结构是 `dataBody_td` + `dataName` + `type`，
与网上流传的 `dataid` / `datatype` 写法完全不同。

### 仍需注意

- 其他学校的页面结构可能与本例（某高校）不同，解析器保留了兼容通道，
  但未逐一验证。若解析为空，用 `probe` dump 原始响应，对照第 3 节调整。
- 资料区条目全是文件夹时要相信递归：根目录只有 8 个 `afolder`，文件都在下一层。
