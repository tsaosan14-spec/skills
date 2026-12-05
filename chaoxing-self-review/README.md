# chaoxing-self-review

把一门课的课件，反向还原成一份**能独立看懂**的单文件 HTML 复习大纲；你卡住时，它补出课件省略的那几步推导。

课件是老师讲课用的提词板：只摆结论、跳过推导、默认你在课堂上已经听过。这个 skill 的存在理由就是**不照抄课件**——只摆结论的地方必须补推导，否则大纲等于废纸。

## 产物

一个 HTML 文件，自带完整样式体系（15920 字符 CSS）：

- sticky 侧栏目录 + 章节锚点
- `.card` / `.cols-2` / `.cols-3` 卡片
- `.f` 公式块（带 `white-space: pre-wrap`）
- `.note.n-hot/.n-warn/.n-info/.n-ok` 四种提示框
- `table.tt` 真值表 / `table.binadd` 二进制竖式（每字符一格，比空格对齐可靠）
- `.fig` SVG 容器、`.steps` 编号步骤、`.vs` 左右对照、`.check` 自测清单
- 打印样式

## 快速开始

```bash
python -m pip install pymupdf python-pptx pillow
python scripts/selftest.py                # 50 项断言

# 1. 解析课件（PDF/PPTX → 结构化索引 + 逐页 markdown）
python scripts/extract_courseware.py --src ./课件 --out ./_review

# 2. 手写 sections.json（章节表，含星级）
# 3. 生成 HTML 骨架
python scripts/build_outline.py \
  --title "计算机组成原理" --subtitle "期末复习大纲" \
  --sections ./_review/sections.json --out ./复习大纲.html

# 4. 渲染验证（必做）
python scripts/verify_render.py --html ./复习大纲.html \
  --widths 520,760,1010,1440 --out ./_review/shots
```

课件还没有的话，用同仓库的 `chaoxing-course-downloader` 下，它俩共用登录态。

## 六阶段链路

| 阶段 | 做什么 | 关键点 |
|---|---|---|
| 0 确认范围 | 哪门课 / 输出到哪 / 重点粒度 | 同名课多班**必须让用户确认教师名**（真实事故：下错班返工 434 MB） |
| 1 取课件 | 下载 + 验证二进制真能打开 | 外教常只有 PPT 导出的 PDF，一样能解析 |
| 2 解析 | `_index.json` + `pages/*.md` | md5 去重——重复上传会让页数虚高 |
| 3 建骨架 | 章节表 + 星级 | 章节顺序按**知识依赖**走，不按 PPT 页码顺序 |
| 4 生成 | 填进 HTML 骨架 | 样式不要重写，用现成 class |
| 5 验证 | 标签配对 + 四档宽度溢出 + 截图 | **必须逐张看截图**，箭头画反都是这么发现的 |
| 6 讲透 | 四段式补推导 | 找认知锚点 → 打掉误解 → 手算算例 → 考场速判据 |

标星规则（没划重点时的默认推断，会明确告知是推断）：★★★ 有完整推导或跨课件重复 / ★★ 有独立小节和公式但无例题 / ★ 只在角落提一句。

## 渲染阶段的高频返工点

| 症状 | 原因 | 修法 |
|---|---|---|
| 多行公式挤成一行 | `.f` 缺 `white-space: pre-wrap` | 补上，本项目最高频 bug |
| 窄屏整页横向抖动 | grid 子元素默认 `min-width:auto` | 给 `main` / `.card` 加 `min-width: 0` |
| 表格右边被裁 | `width:fit-content` + `table{width:100%}` 循环 | 同时给 table 设 `width:auto`（`.tbl-tight` 已封装） |
| 竖式数字对不齐 | `pre` 里空格对齐，中西文混排宽度不一致 | 改用 `table.binadd` |
| SVG 左右大片空白 | viewBox 比内容大 | 裁到内容包围盒 |

## 文件

```
scripts/extract_courseware.py   PDF/PPTX → 索引 + 逐页 markdown（md5 去重、扫描版标记）
scripts/build_outline.py        生成自带 CSS 的单文件 HTML 骨架
scripts/verify_render.py        标签配对 + 多档溢出 + 分屏截图（调本机 Chrome/Edge）
scripts/selftest.py             50 项离线自检
references/explain-patterns.md  讲解四段式 + 五种认知锚点 + 完整拆解实例
```

`verify_render.py` 会自动找本机 Chrome 或 Edge，不需要 Playwright/Selenium。

完整工作流、硬约束、排错表见 [`SKILL.md`](SKILL.md)。
