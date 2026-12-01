# 按实际笔迹排板书

课堂视频和随包样例默认使用浅色方格笔记本，在课程源显式设置 `paper:"grid"`。用户要求其他纸张时再覆盖。视频、板书 PNG 与 HTML 预览采用同一设置；修订后查看实际 MP4 的背景，确认网格和页边线没有被清空。

新课优先把主问题、题图、关键推导和完整结论安排在同一页。新授课先在课程编排中选出重点与难点，再决定各页学生可以独立看懂的关系。习题课给完整题面、示意图、推导和结果留出位置。一条关系需要续页时，下一页原位保留后面实际要用的图、符号和上一步式子。

## 可复用的布局

设页面 `"layout":"lesson-board"`。从上到下使用 `question`、左右并排的 `diagram` 与 `derivation`、底部的 `conclusion`。区域顺序由物理内容决定，各区可用 `zones` 覆盖。长式推导也可选 `full-derivation` 加 `"flow":"measured"`。旧的 `one-page-problem` 仍可使用。

给汉字或 LaTeX 动作指定 `zone`，由程序按笔迹宽高堆叠。使用 `formula_steps` 对齐同列的等号。长式在顶层等号等边界换行，分式、根式及下标一起保留。式子整块过宽时调整区域或按物理逻辑安排续页。关键一句和核心式设置 `emphasis:true`，程序用同色下划线收束。图形用 `relative_to` 定位，显式坐标可用于图内局部标签。发布版保持固定镜头。

用 `id` 或 `board_group` 给图和关系命名。多条笔迹同属一个图时共享组名。续页设置 `"layout":{"preset":"lesson-board","carry":["cart","initial-equation"]}`，把前页这些已写好的笔迹作为本页初始状态。需要延续原生动画时，教案另写新页从哪个物理状态接起。

在首次介绍物理模型的页面，用 `board_group` 将模型轮廓编在一起。把组列入 `layout.prewritten` 后，轮廓可从首帧出现。图内字母、下标、数字、文字说明和推导公式逐笔写，首次引用所需的标注可在口播前的示图环节先落笔。标注与轮廓使用各自的动作 ID。在 `layout.checkpoints` 核对物理对象及标签的出现时刻。续页可用 `carry` 延续前页已经写好的标注。

## 检查学生实际看到的画面

```sh
python3 SKILL/scripts/course.py board-check PROJECT --strict
```

横屏比例的 `review-preview/contact-sheet.png`、板书、PDF 和 TikZ 都来自同一份笔迹。检查小字、上下标、图上单位和字幕区域。普通布局报告仍给出出界、文字重叠和区域密度。新布局的 `board-review-report.json` 按页、口播段和时间列出问题、首次使用的图上标注、应同时出现的式子和完整结论。

`layout.checkpoints` 可给自定时刻指定同屏笔迹。例 `{"cue":"derive","at":{"word":"代入"},"visible":["cart","known-acceleration"]}`。时点可选 `start`、`end` 或语音关键词。图上量的 `scene_labels.first_use_at` 可登记首次实际引用的词。用半透明、颜色和笔迹表示含义时，确保还可以从文字或公式辨认状态。

排推导时，在教案和时间轴为每条关键式写出口播起止词；同一行里分开讲的两式，分别定位。讲“代入”时保留要用的旧式，落笔写新的关系。讲等式结果时依次跟上左边、等号和右边。以正式音轨的词时间为准，找不到关键词就回到讲稿和板书逐项定时。连续播放关键段落，在实际成片中查看笔迹开始、字母与运算首次出现、公式写完这三个时刻，并核对两个书写区间是否重叠。

内置物理模型的轨迹会和当时已经显示的板书比较。原生动画可以从实际场景导出抽样边界到 `layout.motion_boxes`，例如

```json
{
  "cue": "slide",
  "fraction": 0.5,
  "objects": {"block": [220,300,275,346], "track": [145,346,430,356]},
  "disjoint": [["block","track"]]
}
```

这里的框格式是 `[x1,y1,x2,y2]`，对象刚好接触时允许边界相同。只给体积确实应分开的对象登记 `disjoint`。曲面、相互遮挡的三维投影及合法接触优先逐帧看原生预览，必要时登记多组更贴合物体的边界。图中设计为标注物体的标签可用 `label_allow` 记录允许覆盖的板书 ID。

参考 `course.py init PROJECT --example dimension-board`。第二页沿用同一小车图与量纲关系，继续写修正式和结论。

## 核心结论常驻与草稿清屏

在课程顶层设置 `persistent_zones`。一项对应一道题或一段完整的新课推导，从 `start_page` 到 `through_cue` 所在页。用声明顺序安排不同推导的页范围。

```json
{
  "persistent_zones": [
    {
      "id": "motion-law",
      "start_page": "p01",
      "through_cue": "explain-result",
      "rect": [750, 110, 405, 210],
      "action_ids": ["force-law", "velocity-law", "answer"]
    }
  ]
}
```

每个 ID 对应一条逐笔书写的文字或公式动作。给三到五条核心式或结论使用稳定的 ID，板书会按实际落笔时间把它们写入 `persistent` 区。隐去显式 `x`、`y` 可由区域自动排版。已写好的内容续页原位保留，直到 `through_cue` 结束。声明于布局中的非草稿区静态笔迹和题面图片也随页保留。用 `layout.carry` 补充需要保留的其他笔迹，或沿用旧课的续页方式。连续运动跨页时按同一个物理状态安排下一页的画面。

草稿区默认可用已有的 `derivation`、`explanation` 和 `scratch`，也可在 `layout.scratch_zones` 写自己的草稿区列表。为每项清屏给出本页 cue、时点和区域，例如 `"clear_scratch":[{"cue":"substitute","at":"start","zones":["derivation"]}]`。时点也可选 `end` 或 `{"word":"重新整理"}`。区域重排时，后一条口播的板书从腾出的草稿位置接写。写同一句时若用词锚清屏，手动安排这一句前后两式的位置。程序按实测时点核对清屏是否截断书写。

`board-check PROJECT --strict` 用备课时间检查。正式时间轴就绪后，可通过 `board-check PROJECT --measured` 查看同一批检查在实录时间上的位置。抢笔、侵入常驻区、覆盖仍可见的公式、清屏截断等均以错误报告，带画面元素 ID、口播句和时间。紧接的两个笔迹和边界恰好接触的区域可以保留。

图中随物体移动的标记可在手写文字或公式上设置 `"follow":{"x":{"track":"object_x","scale":1}}`，纵坐标同理。初始位置用板书坐标给出，位移由场景状态相对于 `scene_initial` 的变化量乘以 `scale` 决定。先完整写出标记，再驱动对应场景状态。随动位置会进入重叠检查。
