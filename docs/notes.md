# oh? 开发笔记

## 2026-12-30 · 移除手写仿写工作台

- 移除范围：`fastets/handwrite/`（10 个模块）、`fastets/ui/web/handwrite.js`、`tests/handwrite.py`、界面「手写」页与侧栏入口、`--selftest`，以及 `pyproject.toml` / `requirements.txt` 里的 `numpy`、`matplotlib`、`reportlab`、`fonttools` 依赖。
- 保留：应用显示名 oh?、打包名 `Oh.app` / `Oh.exe`、bundle id `com.skyc8266.oh`、数据目录与包名 `fastets`、钥匙串服务名、`DISCLAIMER_VERSION = "2"`。
- `packaging/FastETS.spec` 去掉 matplotlib / reportlab / fontTools 的 hiddenimports 与 mpl 字体裁剪；ffmpeg 单份打包（`imageio_ffmpeg` 排除，改走 `fastets/bin`）保留。
- `style.css` 与 `index.html` 回到 1.0.12 的界面结构（除改名外无差异）；`app.js` 的 `PAGE_TITLES` 去掉 `handwrite`。
- 2.0.0 此前未发布过，公开的更新日志（`RELEASE_NOTES.md`）只记改名，不记手写功能的加入与移除。
- 上文 2026-12-14 / 2026-12-15 两节是手写工作台存在时期的记录，留作历史。

## 2026-12-15 · 单遍采集、自动随机与缺字合成

- 采集从「每字写 3 遍」改成**每字写一遍**（`variantTarget=1`，界面不再有遍数输入）。让同一个字长得不一样改由排版时的随机变换提供：旋转、缩放、位置抖动，加上笔画级 wobble（8 个桶的弹性形变）。为了「不一样」让人把同一个字写三遍太累，写一遍 + 渲染时随机是同类工具（Calligraphr、MarkdownToHandwrite 的两层扰动）的通行做法。
- 缺字不再落到系统字体占位，而是按写过的字自动合成（见下「缺字」条目）。`layout()` 返回 `generated`（字表）、`synth_chars`（合成字形，渲染器合并使用）与 `stats.synthesized`；排版页显示「有 N 个字没写过，已按你的笔迹自动生成」。
- 默认字号 1.0 → 0.84 行高：1.0 时字顶会碰到上一行。
- 采集界面加键盘快捷键：Enter 提交、Esc 重写、Backspace（无笔迹时）撤销。
- 修 `finishVariant` 与 `commitChar` 的配合：`commitChar` 开头查 `strokes` 非空，而旧 `finishVariant` 先把 `strokes` 塞进 `variants` 再清空，导致 `commitChar` 早退。现在 `finishVariant` 直接调 `commitChar`，由它统一收 `variants + strokes`。

## 2026-12-14 · 改名 oh? 并加入手写仿写工作室（2.0.0）

### 改名

- 应用显示名改为 **oh?**：窗口标题、侧栏品牌、`<title>`、`CFBundleDisplayName`。
- 仓库名、PyPI 包名 `fastets`、数据目录 `~/Library/Application Support/FastETS` 保持不动。改数据目录等于让所有用户丢设置、账号和语音样本；改包名等于让 import 路径全部失效，与「改名」这件事无关。
- 打包产物 `FastETS.app` → `Oh.app`（文件名不能带问号），bundle id `com.skyc8266.oh`。

### 手写仿写的架构

- 所有数据是 JSON + 毫米坐标，原点左上、y 向下；PDF 写入时才翻转成 bottom-left。
- 字形坐标空间：UPM 1000，baseline = 0，ascent = 750，descent = -250。采集 canvas 的内边距区域线性映射到这套坐标，前后端只有这一套换算。
- 采集：逐字，**每个字写一遍**（数据结构仍支持多变体，每字最多 6 个）。队列只包含内容里真正用到的字；Markdown 记号和公式内容不进字表。
- 缺字：排版前把内容里没写过的字自动合成（`fastets/handwrite/synth.py`）。结构来自系统楷体（macOS 是 AssetsV2 字体包里的 Kaiti.ttc，路径带 hash 用 glob 找；Windows `simkai.ttf`；Linux 退到 Noto Serif），Zhang-Suen 细化成 1px 骨架，再按从已写字学到的中位字高、宽窄、倾斜重绘成同格式的笔画字形。笔宽不在这里定——渲染器本来就用 kit 的 stroke 画所有字形，所以合成字和真字线条一样粗。结果按（风格签名, 字）缓存到 `handwrite/synth/`，实测 ~6ms/字。标点也能合成；系统字体里没有的字才留在 missing 里。
- 字体（导出 `.ttf` 用）：`fontTools`。笔画是圆头折线，每个线段生成一个胶囊轮廓、全部顺时针；TrueType 用非零环绕填充，重叠的胶囊自然合并，一笔画成的闭环（口）自然成空心。不需要任何布尔几何。
- PDF：reportlab，每个（字，变体，wobble 桶）生成一个 Form XObject，页面里 `doForm` + 平移/旋转/缩放复用。一个字形所有笔画装进同一个 path 一次 drawPath（骨架字形几百段小线段，分开画又大又慢）。代价是文字不可选中，手写体本来也不指望这个。
- 预览：Pillow，字形 3 倍超采样后缓存（key 带 wobble 桶），按变体随机旋转粘贴。预览和 PDF 共用 `typeset.layout` 输出的同一份排版数据，所见即所得。
- 公式：matplotlib mathtext 离线渲染成 300 DPI PNG，不依赖 TeX。已知坑：
  - matplotlib 3.11 起 `MathTextParser.parse()` 返回 6 元组 `RasterParse`（ox, oy, w, h, depth, image），旧版是 5 元组。两种都认。
  - 位图宽高必须用 `image.shape`，不要用返回值里的浮点宽高取整：会差一像素，`putalpha` 报 `images do not match`。
  - 失败结果**不缓存**：首次 import matplotlib 可能并发建字体缓存而失败一次，缓存住就永远坏。
- 纸张识别：Pillow + numpy。
  - 光照校正：把图 resize 到 1/24 再放大回来当背景，`bg - page` 让线条变成正值。
  - 纸张边界取**亮区的首末行/列**，不是最长连续段。横线会把亮行切成多段，取最长段会裁到页脚空白区，结果一条线都检测不到。修之前 20 行的合成纸能过（底部空白不足 25% 高度时触发全图兜底），12 行就翻车。
  - 线检测：行/列暗度投影取峰，阈值 `max(6, 峰值 × 0.3)`，相邻 3px 合并，等距校验后按中位间距重建。
  - 毫米换算依赖用户选的纸张规格：照片里的纸要占满画面（界面有提示），只拍局部时比例会错。
- HEIC：iPhone 默认格式，Pillow 不支持。`paper.open_image` 在 `Image.open` 失败时用 macOS 自带 `sips` 转 PNG（临时目录，`load()` 进内存后再删）。Windows 没有等价兜底，只能提示「图片读不出来」。
- 排版：
  - 贪心断行；中文逐字可断、英文整词不断。行首禁则字符悬挂在行尾（标点不出现在行首），开括号不留行尾。
  - 每字随机：旋转 ±rot、缩放 1±scale_jitter、位置抖动 ±jitter、**笔画级弹性形变**（wobble：两个正弦场按 8 个桶量化，桶 0 不变，1..7 对笔画坐标做 <1.8% em 的位移；桶化是为了让 Form XObject 能复用——每个（字, 变体, 桶）一个 Form）。种子来自 `options.seed`，同一个 seed 预览和 PDF 完全一致；「换一种手气」就是换 seed。写过多遍的老数据仍按变体随机挑。
  - 默认字号 0.84 行高（1.0 时字顶顶到上一行）。行首禁则字符悬挂在行尾，开括号不留行尾。
  - 内容超出纸张行数时自动续页（复制同一纸张格式），不压缩、不裁剪。
- 桥：`fastets/handwrite/api.py` 的 `HandwriteMixin` 混进 `FastETSApi`，方法前缀 `hw_`。
- 无头自检：`--selftest` 不开窗口，在 `FASTETS_HOME` 下依次验 import、公式、排版、PDF，结果写 `selftest.json`、退出码 0/1。`console=False` 的包没有 stdout，所以结果要落文件。

### 打包瘦身

- 原来 ffmpeg 打了两份：spec 的 `datas` 把二进制复制到 `fastets/bin`，同时 `audio.py` 里 `import imageio_ffmpeg` 让 PyInstaller 把带 47 MB 二进制的整个包也收进来。
  - 处理：spec `excludes` 掉 `imageio_ffmpeg`，保留 `fastets/bin` 那份。`resolve_ffmpeg()` 里 `_bundled_ffmpeg()` 优先级高于 `imageio_ffmpeg`，打包后走的正是 `fastets/bin`。
- matplotlib 只保留 DejaVu Sans 四款字体（mathtext 默认字体集），砍掉 CM/STIX 字体族、`sample_data/`、`images/`、`stylelib/`，约 -7 MB。
- 排除 `PyObjCTest`、`numpy.f2py` / `numpy.distutils` / `numpy.array_api`、matplotlib 里非 Agg 的后端。
- 没动的：
  - ffmpeg 本体。原有作业链路的音频解码 / 时长 / 音量分析全依赖它；换成 macOS 的 afconvert 会动到已经能工作的作业功能，收益不值得这个风险。
  - Pillow 的 dylib（jpeg/png/freetype 都要用），砍错会导致图片处理失败。
- 净结果：125 MB → 119 MB（打包产物实测）。新功能（matplotlib + numpy + reportlab + fontTools）本身约 +40 MB，重复的 47 MB 抵消掉了大部分。

### 验证

- `python -m tests.handwrite`：42 项。覆盖存储、字符提取、纸张分析（横线 / 格子 / HEIC）、排版（行数、禁则、变体稳定性、续页）、公式、PDF、TTF、session。
- 无头 UI：Playwright 注入 mock bridge 跑真实页面代码，覆盖 tab 切换、四步面板、canvas 真实鼠标画笔画、撤销、变体提交、队列、排版预览、参数滑块、导出，控制台零错误。
- 打包产物：`FASTETS_HOME=<临时目录> Oh.app/Contents/MacOS/Oh --selftest` 退出码 0。

### 没做 / 已知限制

- 合成字的骨架来自楷体，结构正确但不如本人写的自然；写过的字优先用真实笔迹。
- 纸张照片不做透视校正。拍歪时检测出的行线会略粗，行距用中位数所以影响有限，但仍然建议正对拍摄。
- 公式是印刷体（mathtext），不模仿手写。
- 导出的 `.ttf` 只包含真正写过的字（合成字不写进字体文件）。
- Windows 版未实测；HEIC 兜底只有 macOS 有 `sips`。
