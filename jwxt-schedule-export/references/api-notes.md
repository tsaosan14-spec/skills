# 正方教务系统（jwglxt）接口笔记

实测站点：`https://jwxt.example.edu.cn`（2026-11-22）
学校编号 `xxdm=12619`

## 登录流程

三步，顺序不能乱，Cookie 必须连续。

### 1. 取登录页，拿 csrftoken

```
GET /jwglxt/xtgl/login_slogin.html
```

返回 HTML，里面有：

```html
<input type="hidden" id="csrftoken" name="csrftoken" value="uuid,去横线uuid"/>
```

同时下发 `JSESSIONID` 和 `route` 两个 Cookie。**`route` 不能丢**——它决定后续请求打到哪台后端。

### 2. 取 RSA 公钥

```
GET /jwglxt/xtgl/login_getPublicKey.html
```

返回：

```json
{"modulus":"AKOxPW4Qw1\/WZweufxHF8H+BVHsQDhwPzhQ+GJb7N2qdjp91c\/+0qeRCHhuDjPqwPlRTDN5Zp4sizbop1EQKaIEbzk3HuhDJ6ejCji8fHQemTDvItNE01TmgL3nwAlGbyPCYrdZ3tUoWppHlbiy+r1XpuV7J0pTpc9oDzejBAApB","exponent":"AQAB"}
```

**关键：这是 Base64，不是十六进制。**

很多正方的老教程按 hex 处理（`int(modulus, 16)`），在这个站点会直接抛异常。判据很简单——hex 只含 `0-9a-f`，而这个 modulus 里有 `/` 和 `+`。

正确解：

```python
n = int.from_bytes(base64.b64decode(modulus), "big")
e = int.from_bytes(base64.b64decode(exponent), "big")   # "AQAB" -> 65537
```

`modulus` 解出来 129 字节，多出的 1 字节是 ASN.1 的前导 `0x00`，`int.from_bytes` 会自然吃掉，不用特殊处理。

另外 JSON 里的 `\/` 是转义的斜杠，用 `json.loads` 得到的是 `/`，但如果用正则直接抽字符串，记得手动替换。

### 3. POST 登录

```
POST /jwglxt/xtgl/login_slogin.html
Content-Type: application/x-www-form-urlencoded

yhm=<学号>&mm=<RSA加密并Base64后的密码>&csrftoken=<step1的uuid>&language=zh_CN
```

- 加密用 **PKCS#1 v1.5** padding，不是 OAEP
- 加密结果 Base64 后含 `+ / =`，作为表单值提交时由 requests 自动 URL 编码，不要自己再编一次
- 登录成功会 `302` 到 `/jwglxt/xtgl/index_initMenu.html?jsdm=xs&_t=...`
- 失败时页面里有「用户名或密码不正确」

判断成功的可靠方式：看最终 URL 是否含 `index_initMenu`，而不是看状态码（失败也是 200）。

## 课表接口

```
POST /jwglxt/kbcx/xskbcx_cxXsKb.html?gnmkdm=N2151&su=<学号>
Content-Type: application/x-www-form-urlencoded
X-Requested-With: XMLHttpRequest
Referer: <base>/jwglxt/kbcx/xskbcx_cxXskbcxIndex.html?gnmkdm=N2151&layout=default

xnm=2026&xqm=3
```

`gnmkdm=N2151` 是「学生课表查询」的功能码，缺了会返回无权限页面。`su` 参数放学号，部分版本不校验但不建议省。

### 学期参数

| `xqm` | 含义 |
|---|---|
| `3` | 第一学期 |
| `12` | 第二学期 |
| `16` | 第三学期（短学期） |

`xnm` 取学年起始年：2026-2027 学年填 `2026`。

### 返回结构

```json
{
  "xsxx": {"XM":"姓名","BJMC":"班级","XNMC":"2026-2027","XQMMC":"1","XH":"学号", ...},
  "kbList": [ {...}, ... ],
  "sjkList": [],
  "xkkg": true
}
```

`kbList` 里每条课程关心的字段：

| 字段 | 含义 | 示例 |
|---|---|---|
| `kcmc` | 课程名称 | `数据结构与算法` |
| `xqj` | 星期数字（1=周一） | `3` |
| `xqjmc` | 星期中文 | `星期三` |
| `jc` | 节次 | `12-14节` |
| `zcd` | 周次 | `1-7周,9-12周` |
| `cdmc` | 场地 | `某教学楼501` |
| `xm` | 教师 | `张老师` |
| `kch` / `jxbmc` | 课程号 / 教学班名 | 用于去重 |

**同一个星期+节次可能出现多条**，代表不同周次由不同老师上（例如某课 1-7 周是甲老师、8-17 周是乙老师）。这是正常的，不要合并。

`kbList` 里还塞了大量列表组件用的字段（`pageTotal`、`queryModel`、`pageable` 之类），跟业务无关，忽略即可。

## 实测记录

2026-11-22，账号 `<你的学号>`：

- 登录一次通过，Cookie 三项齐全
- `xqm=3` 返回 32 条，与学校导出的 PDF 完全一致
- `xqm=12` / `xqm=16` 返回 0 条（该学年只排了第一学期）
- 全部 32 条解析为 223 个日历事件，覆盖第 1-17 周

PDF 与接口的交叉验证结果：逐条比对 32 条，**只有一条差别**——PDF 截图肉眼读图时把周六第 10 周毛概误判成 10-11 节，接口给的 `8-10节` 才是对的（PDF 文字层也是 `8-10节`）。

结论：**接口优先于 PDF**。PDF 是打印渲染的结果，肉眼和 OCR 都可能读错；接口是数据源头。

## 待验证

- Cookie 有效期实测还没跑满，暂按「数天」估计
- 双因子/验证码账号的 Cookie 手工注入流程未实测
- 其他学校的 `periods`（作息时间）需要各自补
