---
name: easy-media-multitrack-workflow
description: "Plan, build and run ComfyUI Easy Media MultiTrack (MiniMax H3) videos: read the workflow tab open in ComfyUI, write H3 plan files (tasks, prompts, reference media, timeline audio and video) into it, run it, wait for the results, keep project records and optionally review frames; or patch workflow JSON files for resolution, Project settings and node changes."
---

# Easy Media MultiTrack 工作流

用 H3 规划文件描述影片内容，直接写进用户在 ComfyUI 开着的工作流分页再执行；分页里没存的修改也读得到。规划文件管不到的 Project 与 Editor 设置（采样、保存方式、seed、分辨率等）默认照分页，用户要求时才用 `apply --set` 改；模型等其他节点由用户设定。

## 必守规则

- **写新规划前先读指南并附 `brief`**：新增带提示词的任务（非 `passthrough`）前，先读 [references/craft.md](references/craft.md)、[references/camera.md](references/camera.md)、[references/writing.md](references/writing.md) 与对应 `mode` 的 `references/prompts/*.md`，并扫描 `references/modules/` 与 `references/optional/` 首行（禁止凭记忆跳读）。规划 JSON 顶层加 `"brief": {"camera_mode": …, "modules": […], "optional": […]}`（各项均可选，允许 `{}`；填写了 `modules`／`optional` 时 `apply` 会核对文件名并在送入 Editor 前自动剥除；纯跨页搬移既有规划可用 `--skip-brief`）。
- **用哪个工作流要问**：`plan_workflow.py tabs` 列出开着的分页；存在 ComfyUI 但没打开的工作流可能有几百个，用 `tabs --saved 关键字` 找（列出 key 含每个词的）。用户指名的工作流只对上一个时直接用，没打开也一样，`apply` 会打开原文件。用户没说用哪个，或名称对不上、有几个相近的时，列出来问用户，不要自己挑。用户说「用默认」才用 `assets/templates/v1.3.0-blank-workflow.json`（`apply --file` 开成未存档复本），并提醒用户它的模型文件名可能跟本机不同。
- **执行要明确授权**：只有用户说「执行、生成、出片、排队」时才排入队列；「规划、写进去」只改分页。
- **设置照分页**：Project 与 Editor 的设置不在规划里，默认照分页；用户要求改时才用 `--sampling`、`--set`（见「设置」），交付时列出改了哪些。
- **任务 id 固定**：规划里每段任务都写自己的 `id`（如 `s01`、`s02`），修改时保留。已存结果依 id 对应。
- **以分页为准**：每次修改都先 `read --tab 分页 -o current.json`，在读出来的规划上改再 `apply`，用户在分页里改过的地方（提示词、秒数等）才会留着。不要拿自己之前的规划文件直接套。
- **路径**：素材写绝对路径。ComfyUI 读不到时（agent 在 WSL、容器或另一台机器），脚本会自动上传。
- **生成时不要空等**：工具能在后台执行指令并在结束时通知的（如 Claude Code 的背景指令），用 `submit_workflow.py --tab 分页 --until-done` 放后台，结束前不要查询、不要另外排程。不能的，用 `--wait 540`；返回码 3 表示还在跑，之后 `--status <request_id> --wait 540` 继续等（request_id 只保留一小时，之后用 `--project 专案名称`），不要重新提交。
- **一个专案一次一个执行**：上一次还没结束就不要再排同一个专案。
- **重跑上限**：同一个需求最多自动重新生成 3 轮，再要重跑先问用户。
- **看画面检查默认关闭**：只有 `config.yaml` 的 `AGENT_FRAME_REVIEW: true` 或用户要求检查结果时才用 `review_frames.py`；模型不能看图就不要用，改为回报输出文件。每轮只看这轮重新生成的段落。
- **skill 文件只在用户要求时改**：通用写法（`references/craft.md`）、模块（`references/modules/`）、选用层（`references/optional/`）等 skill 文件，用户要求才修改，怎么筛、放哪里见 [references/writing.md](references/writing.md)「修改写法与模块」。生成中发现的问题在交付时告诉用户，不自己写进 skill。
- **环境**：需要一个开着的 ComfyUI 页面。Codex 等有沙盒的工具要允许连到 ComfyUI 地址（本机网络）。地址依序取用户给的地址、节点包 `config.yaml` 的 `COMFYUI_URL`、`http://127.0.0.1:8188`。
- **Python 与路径**：脚本用 ComfyUI 的 Python：免安装版是 ComfyUI 文件夹旁边的 `python_embeded/python.exe`，其他安装方式用它的 venv（系统的 `python` 在 Windows 上可能只是 Microsoft Store 的空壳）。Windows 上规划里的路径写 `C:/…`，不要写 Git Bash 的 `/c/…`。规划文件用编辑工具写，不要用 shell heredoc，提示词常有引号。

## 选路线

1. **分页 + 规划文件（默认）**：任务、秒数、提示词、参考素材、时间轴上的歌曲或影片、片段 LoRA、专案名称、从第几段跑，以及用户要求的 Project 与 Editor 设置。规划格式见 [references/plan-file.md](references/plan-file.md)，分段与提示词写法见 [references/writing.md](references/writing.md)（通用写法 [references/craft.md](references/craft.md)、拍摄模式与运镜 [references/camera.md](references/camera.md)，画风与影片类型的模块在 `references/modules/`）；**动作转移／人物替换**另读 [references/motion-transfer.md](references/motion-transfer.md)；读分页、套用、执行、等待与纪录见 [references/automation.md](references/automation.md)。
2. **直接改工作流文件**：用户要求修改某个工作流文件，或要做字幕、loader／attention 替换时。按下方「直接改工作流文件」。

## 自动循环

1. `plan_workflow.py tabs` 确认用哪个分页（用户没指定就问）；用户说的工作流没打开时用 `tabs --saved 关键字` 找。
2. `plan_workflow.py read --tab 分页 -o current.json`：看 Project 与 Editor 的设置（`settings`，含 `project_save`、采样、分辨率）、影音轨、输出节点、目前的规划，以及每段已存结果是否还跟内容相符（`status`）。分页内容跟专案纪录对不上时先问用户，要还原就 `apply --from-run last`。
3. `plan_workflow.py probe` 读出歌曲、影片长度，据此分段。
4. 在 `current.json` 上改出规划（空白分页就新写）；分段与提示词按 [references/writing.md](references/writing.md)、[references/craft.md](references/craft.md) 与 [references/camera.md](references/camera.md)，选用相符的模块（writing.md「模块」），提示词用对应 mode 的 H3 指南写。
5. `plan_workflow.py apply 规划 --tab 分页 --project-name 名称`（用户要求改设置时加 `--set`）：有错误就修正规划或设置再套用；确认警告、每段的标签对应（`labels`）、每段的 `status` 与要跑的范围。
6. 用户授权执行后：`submit_workflow.py --tab 分页 --until-done`（放后台）或 `--wait 540`。
7. `plan_workflow.py project --name 名称` 确认每段用哪一版、怎么生成的、接在哪一版后面、有没有备用方式；（可选）`review_frames.py --project 名称 --tasks 重跑的段落`。
8. 需要修改时回到第 2 步，读出目前的规划再改。
9. 用 `plan_workflow.py record` 更新专案纪录的 `README.md`。

## 关键决策

- **专案名称**：同一支影片沿用同一个名称，没改到的段落沿用已存结果。用户要求，或故事、素材、风格大改到算另一支影片时，换新名称并告诉用户。
- **设置**：用户要求改 Project 或 Editor 的设置时，`apply … --set 节点.名称=值`，名称照 `read` 的 `settings`。ComfyUI 照节点定义检查，名称或数值不对时 `apply` 报错、分页不变，照 `errors` 修正。写法、例子与限制见 [references/automation.md](references/automation.md) 第 5 步。
- **保存方式**：`project_save` 默认照分页：`new` 让重跑的段落另存新版本、旧版本保留；`override` 让重跑的段落取代目前的版本，旧版本不留。改成 `override` 必须用户明确要求；需要留版本（如先预览再放大）而分页是 `override` 时，先问用户要不要改成 `new`。
- **跑哪些段**：`status` 来自 Project 自己的检查：`saved` 表示已存结果跟目前内容相符，`edited`（内容改过）、`parent_changed`（接着的前一段改过或换了版本）、`missing`（没有结果）都要跑。`apply` 默认从第一个要跑的段落一直跑到最后。只改了一小段时自己设范围，例如只重跑第 3 段用 `--start 3 --count 1`；范围外还有要跑的段落时 `apply` 会警告。
- **分辨率**：用户要求才改，用 `--set editor.resolution=…` 加对应的子设置（选哪种写法见 [references/multitrack-schema.md](references/multitrack-schema.md)「动态分辨率」）。改之前先告诉用户：已存结果的尺寸会对不上，接续的段落要重跑。`status` 只比内容，改了分辨率或采样方式（single、dual、selflift）后旧段落仍是 `saved`；整支要换就 `--start 1`。只跑后面几段时，Project 在生成前检查接续的前一段：开了 `allow_vae_fallback` 就从那段的影片重建接续，没开就报错 `VAE_FALLBACK_REQUIRED`；但 `context_anchor` 还需要同尺寸／同阶段的锚点段，`allow_vae_fallback` 不会从影片重建锚点，对不上时会报 `ANCHOR_SOURCE`。遇到这类报错时告诉用户，由用户选从锚点段（或第 1 段）起跑、在当前段标 `"anchor": "restart"` 重新起锚，或开 fallback（非锚定接续）。模型、步数变了不影响接续。
- **参考影片（大致模仿动作、走路姿态等）**：视频放在不锁定的视频轨，跟它重叠的任务各自参考自己那一段（从任务开头到下一个任务开头），不用自己剪；片段用 `until` 结束，不要原声就设轨道 `"muted": true`（画面照样参考）。这些任务用 `ref`，可以接续，镜头不用切，但动作只会大致相像。
- **照着影片的动作，又要镜头不切**：两者不能兼得，先说明取舍让用户选：锁定（送入精确时间窗的来源视频，但第一个锁定的任务是新镜头，接缝可能看起来像切镜）或不锁定（镜头连续，动作大致相像）。用了不锁定时，交付时也说明。
- **锁定视频（主体或局部替换、动作转移，完整指引见 [references/motion-transfer.md](references/motion-transfer.md)）**：视频放在视频轨并设 `audio_locked: true`，把对应时间窗的来源视频送入 `<Video 1>`（注意：这是**素材时间对齐**，不代表模型一定逐帧同步动作，需更紧时序时另配 TARA-H3）；未另锁音频时沿用视频原声，另有锁定音频轨时优先用它的音频。只要参考原声、不要输出时，影片轨加 `"soundtrack": "reference"`，原声成为参考 `<Audio N>`，提示词写成参考关系，并写明成品要听到什么（新生成的音乐，或只有环境声）。被锁定的任务依是否直接编辑原片选 `edit` 或 `ref`；视频要盖满这些任务，写法见 [references/plan-file.md](references/plan-file.md)「时间轴影音轨」最后一段，盖不满时 `apply` 报错，分页不变。用户没给片段长度时按连续 10 秒拆分，末段用剩余时长（若所用 LoRA 在 `loras.md` 另有建议片长，优先照 `loras.md`）。
- **主音频／影片原声**：需要原样沿用并驱动节奏（MV、歌词视频、旁白）时，在那条音频或视频轨设 `audio_locked: true`。同类型最多锁一条；音频与视频可各锁一条，并存时音频优先，视频继续约束画面。主音频不只一个候选时先问用户。
- **接续**：换场景用 `shot`，接着上一段用 `context_anchor`（锚定：接缝顺，长镜头逐段的颜色与纹理偏移比 `context_drift` 小），设置见 [references/plan-file.md](references/plan-file.md) 的 `anchor`。以下改用 `context_drift`：被锁定视频的任务（见「锁定视频」）、用户要求时；`context` 只在用户要求时用。`context_drift` 默认 `seam: "soft"`，用户要求接缝贴紧上一段时用 `"clean"`。锚定的长镜头里，场景在这段换掉或一路在变的段落标 `"anchor": "restart"`；新场景会持续好几段时，第一个完整呈现新场景的段也标上。`seam` 与 `anchor` 只用名称；用户给了具体数值才照 [references/continuity-values.md](references/continuity-values.md) 写，不要自己试数值。用户说固定机位的锚定段落逐段变暗时，告诉用户可以关掉上下文噪声（Editor 锚定设置的「上下文噪声」），用户同意才写 `{"noise": 0}`。
- **首帧、尾帧图**：会缩放成影片画面的大小，首帧直接拉伸、尾帧等比裁切。图的比例跟影片不同时，另存一份裁成相同比例的副本再用，不改用户的原档。
- **自己处理素材**：时间轴、`until`、`muted`、`soundtrack` 做得到的（切段、去原声），不要另做副本。做不到的（如裁图）可以用 ffmpeg 另存副本，不改原档；套用时会复制进 ComfyUI，副本放在暂存区也可以。
- **片段 LoRA**：在规划的 `loras` 写规则，用 `at`／`until` 指定套用的任务，读出来的规则修改时保留 `id`；写法见 [references/plan-file.md](references/plan-file.md)「片段 LoRA」。Project 没接 H3 Segment LoRA 节点时 `apply` 会报错，请用户接上，不要自己改节点图；`read` 有 `loras_inactive` 时节点被绕过或静音，规则不会生效，请用户取消节点的绕过或静音。改了某段的 LoRA，那段的 `status` 会变成 `edited`（用到第一次用的 LoRA 文件时是 `pending`），要重跑。
- **选哪个 LoRA**：先 `plan_workflow.py loras` 读 LoRA 说明档（[references/automation.md](references/automation.md)「LoRA 说明档」）。只用说明档里写了、或用户在对话中指名的 LoRA；强度与阶段照说明，说明没写就问；说明写了触发词，就写进套用那几段的提示词。LoRA Manager 的触发词、使用提示只作参考，跟说明档或用户说的不同时以后者为准。用户口述某个 LoRA 的用法时，照用户的原话整理成一节加进说明档（读出全文、加上这一节、`loras --write` 整份写回），不自己补内容，也不动别的 LoRA 的说明。
- **公用媒体**：多段要用同一张图、同一段音频或影片时设 `shared: true`。公用图片排在各段自己的图片之前，每段合计最多 9 张；每条音频或视频轨最多一个公用片段。
- **版本**：用户要某段用旧版本时（`new` 才会留旧版本），用 `plan_workflow.py select --name 名称 --task N --version V` 切换（用户也能在 Project Video Combine 节点勾选）；接在它后面的段落会变成 `parent_changed`，要重跑，`select` 的输出会标出变成 `stale` 的版本。所有段落共用 Project 的 seed；要比较提示词效果时，问用户要不要固定 seed（`--set project.control_after_generate=fixed`）。
- **先预览再放大**：用户要先看一采效果，或要从几个版本里挑一个再放大时，先用 `--sampling single` 预览（`project_save` 是 `new` 才会留下每一版，见「保存方式」），用户同意放大后再用 `--sampling upscale` 放大选定的版本。放大倍率、放大模型、`keep_1st_pass_audio` 默认照分页，用户要求才用 `--set` 改。步骤与生成前的报错（`SAVED_FIRST_PASS_*`）见 [references/automation.md](references/automation.md)「先预览再放大」，处理不了就告诉用户。

## 直接改工作流文件

1. 保留源文件，`scripts/patch_workflow.py inspect WORKFLOW.json` 确认连接的 `easy multiTrackEditor` / `easy multitrackProject`、它们的设置（`settings`，与 `read` 同名）、FPS 和轨道。设置由开着的 ComfyUI 检查，要连得到它。
2. 改时间线、分辨率或音频角色时读 [references/multitrack-schema.md](references/multitrack-schema.md)，写完整的 `track_data`：保留既有对象的 ID 和未知字段，只为新增对象生成 UUID。
3. loader／attention 替换按 [references/template-workflow.md](references/template-workflow.md)；其他情况不改节点图。
4. 写只含实际变更的补丁 plan（设置用 `settings` 的名称，格式见 [references/multitrack-schema.md](references/multitrack-schema.md)「补丁 Plan」），先 dry-run，再写入新文件并重新 inspect：

   ```bash
   python3 scripts/patch_workflow.py apply SOURCE.json --plan PLAN.json
   python3 scripts/patch_workflow.py apply SOURCE.json --plan PLAN.json --output RESULT.json --write
   python3 scripts/patch_workflow.py inspect RESULT.json
   ```

5. 复核节点数、link 数和非目标节点不变量。脚本报告歧义、schema 不兼容或媒体无效时停止，不绕过校验。要在 ComfyUI 打开结果时用 `submit_workflow.py RESULT.json --no-queue`（开新分页）。上传素材见 [references/upload-api.md](references/upload-api.md)，提交与底层接口见 [references/execution-api.md](references/execution-api.md)。

## 交付

说明用了哪个分页（这次打开的要说明，并提醒修改还没存，Ctrl+S 会写回原文件，要保留原文件就另存）、专案名称、用了哪些写法模块、任务与时间轴摘要、锁定轨与公用媒体、每段用了哪些 LoRA、改了哪些设置、要跑的范围，以及有没有上传素材。执行过的再报告 `request_id`、`prompt_id`、最终状态、输出文件与专案纪录的位置；不以「已排队」冒充「已生成」。输出文件的 `type` 是 `temp` 时，提醒用户那是预览档，ComfyUI 重开会被清掉；要保留就把输出节点（如 Save Video）改成存档，或另存一份。各段影片固定存在 `output/easy_media/projects/<专案>/`。
