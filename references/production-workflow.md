# 从备课到局部修订

## 正式课的八步

| 步骤 | 运行或提交 |
|---|---|
| 1. 自我强化 | 用 `start-workflow PROJECT --kind problem` 或 `--kind concept` 扫描自我成长包。开工先读《备课提醒》。文章课另加 `--source-type article`。初始化课程范例时自动扫一次。 |
| 2. 备课 | 按课型写课程源、逐笔板书、教案、学生讲义主 TeX 和每句最终要讲的完整讲稿。填写分段用时、动画、逐笔板书和图中标记的出场顺序。准备普通讲解与关键读式的试音，从本课真实句子选材。 |
| 3. 降低 AI 味 | 使用[随包的文案技能](classroom-language-editing.md)改四份材料。用 `review-plan` 生成完整讲稿、板书文字草稿和讲义 PDF。再用 `review-language PROJECT --lesson-plan … --board … --handout … --script …` 分别登记编辑观察。 |
| 4. 制作全课无配音视频并审教案 | 制作全课动画和逐笔板书，包括用同一套笔迹写出的图中文字、字母、数字和下标。同一时刻只写一处，标记写完后随对应对象移动。先按[试音说明](../assets/starter-kit/voice-trial/README.md)录制并登记本课试音，再用 `preview PROJECT --renderer manim` 或 `--renderer motion-canvas` 按试音节奏渲染全课无音轨 MP4。用 `review-plan` 更新教案链接和预计时长，用 `review-language` 登记本次四份材料检查，再用 `review-packet` 把无配音视频和单独的试音一并提交。等待整套材料确认后，以 `approve-plan --feedback` 登记实际确认原话。 |
| 5. 正式配音 | `build PROJECT --video` 读[读音卡包](../assets/pronunciation-cards/README.md)和[目标音色包](../assets/target-voice/README.md)。逐次看词义、拼音与连读，对应字母、希腊字母、公式、函数和分组。读音计划保存于 `classroom-pronunciation-plan.json`。支持指定读法的配音后端使用逐句匹配，其他后端也要从实音确认全部要求。用 `speech_group` 把因落笔拆成多条 cue 的连续语段合起来录。正式请求与复录统一走音色锁，合成前核对当前获批试音、逐段音频凭据和母带前置报告。 |
| 6. 按实录时间合成 | 沿用已审的画面与引擎。按第 5 步正式录音的实测时间重新对齐动画、逐笔板书、图中标记及字幕。 |
| 7. 审成片 | 逐处检查最终 MP4，不遗漏任何一句口播。听术语、公式中具体的运算和字母、上下标、字母实际出现次数和语流，检查画面对应的落笔、图中标记和字幕，同时检查动画中的遮挡与穿模。发现错音，扩到讲清同一意思的整段重录，再从新 MP4 检查。作者给出的每处反馈从同一新版截出完整改后句，句间问题保留相邻两句，并按原反馈顺序附时间和可播放音频。[取音与送审](viewer-feedback.md#把修好的句子送作者试听) |
| 8. 核查流程、人工审核并交付 | 检查前七步，送审当前 MP4、讲义 PDF 和可编辑源文件。逐条处理人工意见并重新送审。当前版获人工回复「可以了」后用 `finalize` 交付。 |

`init --kind` 新建项目自动启用 `classroom_workflow_version:1`。手工建立的新课和习题课也设置这个字段，并设置 `review_required:true`、`speech_review_version:1` 和 `term_inventory_version:2`。复查已有历史 MP4 时，可沿用该课的审查入口。

## 制作中的等待与继续

正式制作开始后，先做完第 1 至第 4 步的材料准备，再把整套材料送给用户审阅。`status PROJECT` 返回 `wait_for_user: true` 时等待用户确认这一版。确认后的第 5 至第 8 步由制作者持续推进。发现时长偏差需要改变教学内容、或复查需要改动已批准材料时，把新版教案、完整讲稿、板书、讲义、无配音视频和试音备齐，再回第 4 步等待确认。

耗时的配音、渲染、视频合成和成片检查可分批运行。定期查看任务状态，遇到可修复的问题就在当前制作中处理。每次汇报后继续运行能推进的步骤。第 7 步由制作者根据实际 MP4 完成听审、画面复查、整段重录和复测。自动识音结果用于定位疑点，实听结果用对应记录入口登记。颁发正式交付前以当前 `delivery-files.json` 中的 `reviewed` 状态为准。

第 4 步可以把待确认的试音和其他材料一起装入 `review-packet`。收到作者对整套材料的实际确认后，以同一次回复依次登记 `review-packet --author-confirmation` 和 `approve-plan --feedback`。正式配音仍要复查所用模型、参考音色和已确认录音。

## 五组材料在哪一步用

首次安装或换电脑时，可在正式备课前用斜面样例跑一遍。第 2 步按需拿长课模板编排、用参数动画搭模型、选配音配置和试音材料。第 4 步提交独立的实录试音和全课无音轨 MP4。第 5 步沿用确认的配音配置，第 6 步按实录时间把动画、板书和字幕排进成片。各组材料的用法见[随包材料表](../assets/starter-kit/README.md)。

试音先由制作者审听，再交用户确认整套材料。稿件修改后，以新版完整讲稿录制和送审。正式录音逐句使用批准的讲稿，排版或音素提示服务于原句的完整朗读。教案给出全课预计值。终审比较选定 MP4 的实测时长与送审预计值，差距超过预计值的 8% 或 15 秒中的较大者时，调整课的内容或编排并再次送审。需要延长时补先修、推导或变式，保持正常语速与落笔速度。

第 7 步查到错音属于成片修订。用 `revise --cue` 圈定完整语段，同一个 `speech_group` 整组重录。改了已批准的讲稿、板书、动画或讲义时重新提交整套材料。发现实际漏过一个阶段时，用 `start-workflow` 开新一轮。旧的批准、试音记录、全课无配音视频和正式时间轴不能通过新一轮的流程审查。

## 最终交付

正式渲染先输出候选视频和 `delivery-candidate.json`。先 `handout-pack PROJECT` 固定本版讲义，再运行：

```sh
python3 SKILL/scripts/course.py quality-check PROJECT --stage final --video-file video.mp4
# 实际观看和试听后，按 quality-report.json 的 manual_review.items 逐项登记。
python3 SKILL/scripts/course.py review-final PROJECT --task ITEM_ID --token ITEM_TOKEN --reviewer 制作者 --evidence '具体句子、画面或时间位置以及实际观察'
python3 SKILL/scripts/course.py submit-final PROJECT --video-file video.mp4
# 将本次编号及 MP4、学生讲义和源文件发给人工审核者。
# 收到人工对这个版本明确回复「可以了」时，照录原话。
python3 SKILL/scripts/course.py approve-final PROJECT --video-file video.mp4 --revision REVISION --reviewer 作者 --reply '可以了'
python3 SKILL/scripts/course.py finalize PROJECT --video-file video.mp4
```

`review-final` 记录制作者实际观看和试听所得的观察。逐句登记术语、声调、字母次数、重读、接缝和公式落笔。制作者完成检查后，用 `submit-final` 生成当前审阅编号。把审阅件发给人工，并原样登记其回复。当前编号取得人工明确回复「可以了」后，`finalize` 生成正式交付记录。

收到修改意见时，用 `feedback-final PROJECT --revision REVISION --reviewer 作者 --location '位置' --feedback '原话'` 登记。每条对应到成片时间、讲义页码或具体公式。先确认问题，再按影响范围修订。错音与卡顿重录完整语段，回到新版 MP4 检查原句、前后接缝和落笔。讲义修改后重新编译并检查相关页和相邻页。用 `resolve-final PROJECT --revision REVISION --issue ISSUE --action revised --evidence '修订和实际复查结果'` 记录证据。如果原话需要解释或涉及取舍，用 `--action explained` 写明理由，交人工决定。所有意见有处理记录后重新送审并等待明确回复。可跨课程使用的反馈写回自我成长包。

记录绑定课程源、选定 MP4、时间轴和讲义回执。换音、改板书或讲义会使旧记录失效。交付带字幕文件时，两条命令指定同一个文件名。

公式按完整表达式比较，布局空白会归一化；增加了项的式子不会因子串命中而通过。讲义使用等价写法时明确登记 `handout_result`，保留实际板书 result，并检查两式等价。全部笔迹都检查同时书写，包括未登记为推导的笔迹。

修订追踪整课参数、音频和动画依赖、页面设置、删句后形成的新接缝，以及依赖已改口播的后续推导。多段课程组装保留审阅、讲义、流程版本和编排设置。

| 现在要做什么 | 入口 | 审阅依据 |
|---|---|---|
| 准备一节课 | 先 `start-workflow`，按课型填写课程源，再走整套送审 | 教案、完整讲稿、板书、全课无配音 MP4、学生讲义、实录试音、预计时长 |
| 继续制作 | `status PROJECT` | 课程源、教案签名、实际时间轴、导出记录、最终检查报告 |
| 正式制作 | 作者确认整套材料及试听后用 `approve-plan`，再 `build PROJECT --video` | 使用当前已确认讲稿和实际配音时长落笔 |
| 只做审查 | `quality-check PROJECT --stage final` | 当前 MP4、术语逐处清单、字母与上下标、画面、讲义 |
| 修某几句 | `revise PROJECT --cue 页/句`，可重复指定 | 该句及前后接缝、同步落笔、对应讲义位置 |
| 改符号或方向 | `revise PROJECT --convention 约定名` | 引用这一约定的步骤和后续推导；重审对应图和教案 |
| 只听改动处 | 本次导出后 `repair-reel PROJECT` | 最终 MP4 中的完整句子与相邻接缝，见 revision-review |
| 整片连听 | 成片检查自动生成 `final-speech-continuity.json` | [连贯性复核](speech-continuity.md)，按实音确认词内停顿、公式接续和邻句 |
| 交付讲义 | `handout-pack PROJECT` | 打包的 LaTeX、TikZ 及依赖，在空目录解压编译两遍所得 PDF |

以上入口均由 `python3 scripts/course.py` 调用。内容编排仍由教学目标决定。新授课要给学生一条可抄下的完整定义或定律，习题课要让图上的量进入每一步推导。多个字母在同一行出现时，口播也要说清运算顺序。

## 教案里的一个推导步骤

正式新课或习题课在 lesson.json 设置 `workflow_version: 1`，指定 `handout_source` 为主 TeX 文件，在已有的 `pages[].derivation_steps` 补下面的字段。旧课迁移可以从一个步骤开始，直接补上 spoken_anchor 与 handout_label 即对该步生效。

```json
{
  "id": "zero-moment",
  "cue_id": "radial-push",
  "action_id": "moment-zero",
  "result": "\\tau_O=Fd=0",
  "reason": "作用线过 O，从 O 到作用线的垂距为零。",
  "question": "沿着半径推，对 O 的力矩有多大？",
  "requires_visible": ["origin-O", "force-line"],
  "spoken_anchor": "力臂等于零，所以对这点的力矩也是零",
  "handout_label": "eq:zero-moment",
  "uses_conventions": ["origin"],
  "depends_on": ["moment-arm"]
}
```

把 question 真正写到提问的板书上。requires_visible 使用同页板书的对象或组合编号。handout_label 放在对应公式的 LaTeX 环境内。spoken_anchor 应当逐字出现在该句口播中且只出现一次。全课物理约定放在 `conventions` 对象里，比如 `{"origin":"取门轴 O 为取矩点"}`。同页先修步骤用 depends_on；跨页引用用 upstream_steps，例如 `["p01/moment-arm"]`。做教案时查问题、图和公式之间的物理含义。时间轴审查核实先后顺序、发言时间内的实际笔迹和两行公式的重叠。缺少能对齐的逐词时间时只记整句证据，制作者需听看该句原片。

## 改过的地方怎样复查

先改课程源，再运行 revise 写入 revision-plan.json，然后按 status 给出的入口继续。已导出的新课保存上一版的内容、音色、时间轴和视频摘要。制作端会找出内容变化的句子；只换录音且讲稿相同时显式指定 --cue。音色配置改变时覆盖全课。约定改变而步骤尚未标注时，整课进入复查。改物理量、图或推导后，重新生成教案交作者确认。

配音修订先扩到讲完同一个意思的相邻句，在相应语段的全部 cue 上登记改动，再用同一音色一次重录整段。原有制作命令复用能命中的音频缓存，并按实际时长重排笔迹、字幕和后续页面。repair-reel 从这次导出的 MP4 截取改动范围及相邻发言，保留句间实际停顿；相邻片段重叠时合并。index.json 保存视频时间、文件摘要和后续起点发生移动的句子。听过的成片换版以后，以新成片取样。只有旧 MP4 的作品先恢复课程源和准确时间轴；旧版缺少导出凭据时，status 会给出需要补做的步骤。

复录后重导时，独立单元使用局部时钟计算指纹。较早语段的时长改动会移动后续单元的全局起点，单元内的画面和声音相同时仍可复用。重导生成本版字幕，再从实际新 MP4 执行 `repair-reel`。参见[分段渲染与强制重导](renderers.md#按语段组增量重导)。

## 全课声音修订账本

报告字母错读、多读或术语断开时，先核实用户指出的是哪一个字母或完整术语。执行 `term-inventory`，在逐句盘点中补齐新词和语境。输出的 `revision_occurrences` 列出出现编号、语段和原句位置。正式课先完成逐句语义盘点。

```sh
python3 SKILL/scripts/course.py term-inventory PROJECT
python3 SKILL/scripts/course.py revise PROJECT --letter m
# 可用 --term '切向分量' 或 --occurrence ID 选中同一类的全部出现位置。
```

指定一个出现编号也会登记同类的全部位置。普通图文改动继续使用 `--cue` 和 `--convention`。声音问题按上面的字母、术语或出现编号登记，即便作者最初只提供一处时间。一个语段有多处目标时，可复用同一次整段重录，每处分别复查。账本里的原时间来自动作对应的正式时间轴，有可靠词级位置就记录词级时间，其余记录所在语段起点。

账本 `revision_ledger.json` 保存每处状态和流转记录。登记为 `registered`，完成不同的录音并记下实际采纳的音频指纹后为 `rerecorded`。合成时比较编码母带和实际解码 MP4 的音轨指纹，确认到片后为 `muxed_in_mp4`。程序保留重录语段和片中解码音段的指纹。重编码或烧录字幕生成新 MP4 后，旧版试听凭据失效。

```sh
python3 SKILL/scripts/course.py repair-reel PROJECT
python3 SKILL/scripts/course.py review-revision PROJECT --occurrence ID --status verified --reviewer '制作者' --evidence '听到单音节 m，前面没有多出的数词，和后面的乘号连得自然'
python3 SKILL/scripts/course.py review-revision PROJECT --occurrence ID --status waived --reviewer '制作者' --evidence '在实际成片听到单位圆完整连读' --reason '原音正确，保留原录音'
python3 SKILL/scripts/course.py quality-check PROJECT --stage final
```

`repair-reel` 从账本当前 MP4 取音，并在 `revision-review/试听清单.html` 显示当前成片哈希前八位、每类总数、已替换入片数、豁免数和待复查数。清单用于制作端逐处试听。送作者的修订试听挑出实际修好的整句。豁免只用于核实原音正确且有证据表明原录音保留的条目，登记时附审听者、实际听到的内容与理由。复查和豁免均绑定本版 MP4 和对应取音片段。

成片检查和 `submit-final` 共用覆盖率门禁。每一处须在当前 MP4 上达到 `verified` 或 `waived`。有漏项时报告出现编号和时间。旧课若只有 MP4，先恢复对应课程源及时间轴，再以既有正式导出入口建立底片凭据。

### 在试听页逐处审核并回灌

运行 `repair-reel` 后打开生成的 `revision-review/试听清单.html`，音频和页面放在同一个导出目录中。填写审听者姓名，每个出现位置分别登记「通过」「豁免」或「需重录」。已替换入片的语段选择通过并写实听结果。原音正常时选择豁免原因，必要时补备注。需重录要选问题标签，写出整段的重录要求。未处理的提示项默认折叠，人工确认需重录后进入阻断账本。

点「一键导出审核结论」并把 JSON 发回制课对话。浏览器限制剪贴板时，可从页面复制选中的文本或下载 JSON。

```sh
python3 SKILL/scripts/course.py apply-review PROJECT --input review-xxxxxxxx.json
python3 SKILL/scripts/course.py apply-review PROJECT --input - < review-xxxxxxxx.json
python3 SKILL/scripts/course.py revise PROJECT --occurrence 出现编号
```

回灌会先校验全部结论对应的成片、时间轴、出现位置及实际播放片段。过期条目会使该批拒绝。可分次提交当前页面上已经审核的项目。重复提交同批结论可补做中断的学习同步，已登记的结论不会重复追加。回灌后的页面显示当前审听进度。换版后应从实际新 MP4 重新截取和审核。

两次识音或两个声音窗口在同一目标位置得出不同结果时，`quality-check` 登记为 `disputed_needs_human`。试听清单高亮具体差异，提供当前 MP4 对应的整句。原音正确时登记人工试听结论，需修订时用 `revise --occurrence ID` 选中语段，整段复录并从新成片复查。同一版 MP4 重复扫描保留该版人工结论。

成片检查还从 MP4 解码音轨筛查四类疑点：句间静音短于 150 毫秒、非标点换气处句内静音超过 600 毫秒、短点击和爆音、相邻语段响度差超过 6 dB。句间急接、接缝爆音和响度跳变会自动登记并截取前后两句。句内停顿和其他点击声在 `final-speech-continuity.json` 按位置列出，供制作端复听。

## 可编辑的学生讲义

handout 填供教案审阅的学生文件；handout_source 指向主 TeX 文件。题图和推导中的图使用 TikZ，按题干和推导顺序放入讲义。打包同时沿 LaTeX 引用收集文件，并由 XeLaTeX 记录这份讲义实际打开的本地输入，包括宏选中的图和数据文件。希望学生拿到的其他可编辑素材可以用 handout_assets 显式列出。课程私有文件使用相对路径。源码包在空目录中使用 XeLaTeX，依赖系统 TeX 发行版和字体；引用缺失、标签未解析或使用包外的私有源文件时会报错。此流程适用于两次 XeLaTeX 即可生成的讲义。handout-delivery 目录保存 PDF、源码 ZIP 和两者对应的输入摘要。

## 验证一次升级

运行 `python3 scripts/workflow_eval.py --output 本次.json`。下次加 `--baseline 本次.json` 查看退步的检查项。受控用例覆盖图、公式和口播的同步，整课修订漏项、识音分歧之下的送审阻断，以及从实际合成的 MP4 截取前后两句。课堂节奏仍可参考作者认可的第 43 届第二题原版。自然连读和音色由制作端试听实际成片确认。

## 项目驾驶舱

在课程根目录打开 PROJECT_STATUS.md。制作、复查或修改命令执行后自动更新，显示所处步骤、当前 MP4、已知阻断、通过的门禁和下一步。体检、各独立语音检查、字幕和试音命令带课程路径时也会刷新。执行失败会留下当次命令的失败情况。审核状态以实际审批及质检凭据为准。
