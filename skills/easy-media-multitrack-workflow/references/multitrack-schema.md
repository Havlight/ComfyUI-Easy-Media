# MultiTrack 数据与编排规则

本参考用于创建或调整 `easy multiTrackEditor` 的 TRACK_DATA。当前项目的前端类型定义位于 `frontend/src/types/multitrack.ts`，实际执行逻辑位于 `nodes/basic.py`。

## 动态分辨率

`resolution` 是 `easy multiTrackEditor` 的 DynamicCombo widget，不属于 TRACK_DATA。改开着的分页用 `plan_workflow.py apply --set editor.resolution=标签 --set editor.resolution.子字段=值`，改工作流文件用 `patch_workflow.py` 补丁的 `editor` 区块，写法相同：标签写在 `resolution`，子字段写成 `resolution.子字段`（如 `resolution.width`）。ComfyUI 会按所选标签重建子 widget，不要手工假设数组下标。

| 需求 | `resolution` 标签 | 子字段（`resolution.` 之后） |
| --- | --- | --- |
| 输出固定预设尺寸 | 如 `1344 x 768 (16:9)` | 可选 `resize_method`，默认 `stretch` |
| 明确自定义宽高 | `width x height (custom)` | `width`、`height`，可选 `resize_method` |
| 跟随首个视频比例 | `width x height (auto)` | 可选 `resize_method` |
| 固定短边或长边 | `width x height (shortest)` / `width x height (longest)` | `resize_to_pixel`，可选 `resize_method` |
| 按比例和总像素预算 | `width x height (megapixels)` | `aspect_ratio`、`megapixels` |

选择顺序：用户给出精确宽高时用已有 fixed preset，若没有对应预设则用 custom；只给横竖屏或画幅比例与质量/像素预算时用 megapixels；要求保持源视频比例时用 auto；要求“短边/长边为 N”时用 shortest/longest。用户没有表达分辨率意图时保留当前设置。模型 format 的默认尺寸只是参考，不能覆盖用户明确要求。

### 自然语言中的 MP 与比例

把不区分大小写的 `mp`、`Mpx`、`megapixel(s)` 或“百万像素”视为 megapixels 单位。`0.9mp`、`1 MP`、`0.8 megapixels` 等表达直接选择 megapixels 模式，并原样提取数值。同句中的比例映射为 DynamicCombo 的完整 `aspect_ratio` 值：

| 用户比例 | `aspect_ratio` |
| --- | --- |
| `1:1` | `1:1 (Square)` |
| `2:3` | `2:3 (Portrait Photo)` |
| `3:2` | `3:2 (Photo)` |
| `3:4` | `3:4 (Portrait Standard)` |
| `4:3` | `4:3 (Standard)` |
| `9:16` | `9:16 (Portrait Widescreen)` |
| `16:9` | `16:9 (Widescreen)` |
| `21:9` | `21:9 (Ultrawide)` |

例如“生成 16:9 0.9mp 大小的视频”无需追问，直接规范化为：

```json
{
  "resolution": "width x height (megapixels)",
  "resolution.aspect_ratio": "16:9 (Widescreen)",
  "resolution.megapixels": 0.9
}
```

MP 数值不得换算为宽高或四舍五入。若只有 MP：当前已经是 megapixels 模式则保留其 `aspect_ratio`；否则可根据明确的横屏/竖屏语义选择 `16:9`/`9:16`，仍无法确定时询问。精确宽高、比例与 MP 互相矛盾时也应询问。

custom 示例：

```json
{
  "resolution": "width x height (custom)",
  "resolution.width": 1024,
  "resolution.height": 576,
  "resolution.resize_method": "crop"
}
```

宽高要是 8 的倍数。可用 `resize_method` 为 `stretch`、`resize`、`pad`、`pad (white)`、`pad_edge`、`pad_edge_pixel`、`crop`、`pillarbox_blur`。需要保留完整画面时优先 pad/resize，需要铺满画布且允许裁边时选 crop；不要在用户未提出时擅自改变已有 resize method。

## 时间语义

- `start_frame` 包含，`end_frame` 不包含；片段帧数为 `end_frame - start_frame`。
- 秒转帧使用 `round(seconds * frame_rate)`，每个片段至少 1 帧。
- 同一轨道中的片段按 `start_frame` 排序且不得重叠；允许间隙。不同同类轨道可独立编排。
- 有片段时，`total_length` 应为所有轨道最大 `end_frame`。无片段时可保留编辑器当前默认长度。
- 修改 FPS 时，应按时间比例重映射所有片段边界、`origin_start_frame` 和 task marker，而不是只改 `frame_rate`。

## 顶层对象

```json
{
  "muted": false,
  "volume_db": 0,
  "task_markers": [],
  "task_overview": false,
  "tracks": [],
  "total_length": 240,
  "frame_rate": 24
}
```

轨道 `type` 为 `task`、`video`、`audio` 或 `subtitle`。保留现有未知字段，以兼容新版本。

## 通用轨道与片段

```json
{
  "id": "uuid",
  "name": "Video 0",
  "type": "video",
  "color": "var(--primary)",
  "muted": false,
  "solo": false,
  "volume_db": 0,
  "locked": false,
  "segments": [
    {
      "id": "uuid",
      "start_frame": 0,
      "end_frame": 120,
      "color": "var(--primary)",
      "content": {}
    }
  ]
}
```

新建轨道时优先使用项目已有颜色 token：task 为 `var(--multitrack-task-bg)`，video 为 `var(--primary)`。保留现有轨道自己的颜色。

## 任务片段

```json
{
  "media_type": "none",
  "task_mode": "ref",
  "continuity_mode": "shot",
  "ref_image_size": "match",
  "images": [],
  "user_prompt": "用户提示词",
  "system_prompt": "",
  "user_prompt_variant": "a",
  "user_prompt_b": "",
  "muted": false,
  "volume_db": 0
}
```

- `task_mode`: `default`、`l2v`、`ref`、`edit`、`passthrough`。
- `continuity_mode`: `shot`（独立镜头，首段固定为 `shot`）、`context`（普通上下文衔接）、`context_drift`（上下文漂移控制）或 `context_anchor`（上下文锚定）；其他值会被拒绝。
- `drift_taper_steps`（可选，0–12 的整数，默认 4）、`drift_taper_floor`（可选，0–1，默认 0）与 `drift_taper_low_only`（可选布尔值，默认 false）：仅对 `context_drift` 生效，调整衔接处的渐变；4 步、权重 0 即原本的漂移控制，0 步为不渐变。保持默认值时删除字段；用户没有要求时不要添加。
- `anchor_noise`（可选，0、0.6、0.8 或 1，默认 0.8）、`anchor_attention`（可选布尔值，默认 true）与 `anchor_restart`（可选布尔值，默认 false）：仅对 `context_anchor` 生效，见 [plan-file.md](plan-file.md) 的 `anchor`。保持默认值时删除字段；用户没有要求时不要添加。
- `ref_image_size`: `match` 或 `max`。
- `images` 最多 9 张；`ref`／`edit` 按列表顺序对应 `<Picture N>`，`default`／`l2v` 仅实际生效的首尾帧对应 `<Picture N>`（接续段略过首帧，见 [writing.md](writing.md)）。
- 编辑已有任务时保留未要求改变的 `system_prompt`、prompt variant、连续性和参考图策略。
- 若当前 variant 为 `b`，应修改 `user_prompt_b`；否则修改 `user_prompt`。不要无意切换 variant。

任务参考图：

```json
{
  "id": "uuid",
  "source_type": "input",
  "file_path": "codex/session-123/reference.png",
  "file_name": "reference.png"
}
```

`source_type` 可为 `input`、`output`、`local`、`url` 或 `slot`。字段必须与来源匹配：input/output 用 `file_path`，local 用 `local_path`，url 用 `url`，slot 用 `slot_name`。不要把本机绝对路径标成 `input`。

上下文分段需要反复使用同一张参考图时，可在图片项上设置 `"shared_reference": true`。该图片会成为公用图片，自动排在每个任务片段的私有图片之前；公用和私有图片合计仍不得超过 9 张。不要为了共享而在每个任务中手工复制相同图片。

### 任务参考视频与音频（仅 `ref`、`edit`）

`content.videos` 与 `content.audios` 是该任务自己的参考列表，其他模式会忽略它们。项目格式与任务参考图相同，另有：

- `fit`（仅音频，布尔值）：`true` 截到片段长度；上传项默认 `false`，即整段使用，最长 15 秒。视频一律截到片段长度。
- `soundtrack`（仅视频，布尔值）：是否带原声，带原声时占用一个 `<Audio N>`；默认跟着素材：有音轨就带，`has_audio: false` 的视频不带。
- `has_audio`（仅视频，布尔值）：素材是否有音轨。Editor 会自动检测并写入视频片段与上传项，通常不必手写。
- `muted: true`：只在此片段排除该项。
- `shared_reference: true`：上传项加到所有片段。设为公用时不移动任何项目：原片段位置不变，其他片段加在最后，已满 3 个的片段会超过上限而不使用它。

时间轴上覆盖该片段的影音轨会自动成为参考。要调整它们的顺序或设置，写占位项 `{"id": "uuid", "source_type": "track", "track_id": "<轨道 id>"}`；对应公用片段时再加 `"segment_id"`。占位项可带 `muted`、`fit`（时间轴项默认 `true`；`false` 时从片段起点最多取 15 秒）与 `soundtrack`。没有占位项的时间轴参考排在最前，之后依列表顺序；每段最多使用 3 个视频与 3 个音频。上传的参考只作参考，不会混入输出音轨，也不参与音频锁定。

静音或 `audio_locked` 的音频轨默认不作参考。占位项的 `muted` 可以覆盖默认值：`true` 排除，`false` 让这类轨道也在此片段作参考（例如锁定的台词轨同时当声音参考）。作为参考时不受输出静音影响。

视频轨锁定时，锁定的视频固定为 `<Video 1>` 并对齐生成画布，其他参考视频照常排在后面，总数仍最多 3 个。

```json
{
  "task_mode": "ref",
  "audios": [
    {"id": "uuid-1", "source_type": "input", "file_path": "voice/line01.wav", "file_name": "line01.wav"},
    {"id": "uuid-2", "source_type": "track", "track_id": "bgm-track", "muted": true}
  ]
}
```

## 上下文漂移控制模式

`context_drift` 是“上下文漂移控制”衔接模式：沿用前一段的场景和运动上下文，同时允许模型根据参考视频替换主体、人物、物体或局部区域。用户提供视频作为主体替换、人物替换、物体替换、服装/脸部等局部替换参考时，按以下规则编排：

- 将范围内第一个被锁定的 task segment 设为 `shot`（时间轴首段或锁定视频的起始段不接续前序画面），后续 task segment 的 `content.continuity_mode` 设为 `context_drift`。
- 参考视频放在 video track，并覆盖全部目标 task segment 的时间范围。若它还需要跨任务作为模型参考，在视频片段 `content` 上设置 `shared_reference: true`。
- 在该 video track 设置轨道级 `audio_locked: true`，让源视频时间驱动生成；同时只把其他 video track 的 `audio_locked` 显式设为 `false`。若要替换原声，可另锁定一条 audio track，后者会优先作为音频来源。仅沿用视频原声时，锁定前确认视频包含可用音轨并覆盖全部目标 task segment。
- 用户明确指定片段长度或边界时以用户要求为准。否则按连续 10 秒拆分 task segment：每段帧数为 `round(10 * frame_rate)`，最后一段使用参考视频的剩余帧，不补齐、不丢弃余数，也不创建空末段。参考视频本身可保留为覆盖完整范围的单个 video segment，无需为每个 task segment 重复复制。
- 用户明确要求去掉、替换或不保留参考视频原声时，不自动锁定该 video track，并按用户指定的音频方案处理。

## 视频与音频片段

```json
{
  "media_type": "video",
  "source_type": "input",
  "file_path": "codex/session-123/clip.mp4",
  "file_name": "clip.mp4",
  "duration": 5.0,
  "muted": false,
  "volume_db": 0,
  "speed": 1
}
```

音频把 `media_type` 改为 `audio`。素材原始时长可用 `ffprobe` 获取；时间线时长按用户目标、裁切和速度决定。若用户要求素材与任务片段对齐，应复用相同的 `[start_frame, end_frame)`，不要仅依靠相近秒数。

## 音频锁定决策

`audio_locked` 是 audio/video 轨道级字段。锁定 audio track 会沿用其音频；锁定 video track 会让生成画面遵循视频轨道时间线，并在没有锁定 audio track 时沿用视频原声。两种锁可以同时存在；此时 audio track 优先作为 `audio_lock` 的音频来源，video track 仍负责画面时间线。它与轨道的 `locked` 不同：`locked` 只禁止时间线编辑，不能代替 `audio_locked`。锁定的 video track 可设轨道级 `soundtrack: "reference"`：画面时间线照旧，原声仍作参考，但不沿用为输出音频（等于没有锁定音频）；不设时原声就是输出音频。

```json
{
  "id": "music-track",
  "name": "Master Song",
  "type": "audio",
  "audio_locked": true,
  "muted": false,
  "segments": [
    {
      "id": "song-segment",
      "start_frame": 0,
      "end_frame": 240,
      "content": {
        "media_type": "audio",
        "source_type": "input",
        "file_path": "codex/mv/song.wav",
        "file_name": "song.wav"
      }
    }
  ]
}
```

同一个 TrackData 最多可有一条 `audio_locked: true` 的 audio track 和一条 `audio_locked: true` 的 video track。切换同类型锁定来源时，应把该类型的其他轨道显式设为 `false`，不要清除另一种类型的锁。不要把 `audio_locked` 写进媒体片段的 `content`；旧版片段级字段仅用于兼容迁移。

根据上下文按以下顺序判断：

1. 用户提供视频用于主体或局部替换且未要求移除/替换原声时，锁定该 video track。
2. 用户明确指定“锁定”“主音轨”“沿用原声”“不要重生成音频”时，使用其指定的 audio/video 轨。
3. MV、音乐视频、歌词视频、卡点视频、舞蹈视频、按歌曲节拍或完整歌曲时长生成画面时，将歌曲/配乐主轨锁定。
4. 旁白、播客或对白是视频时长与镜头节奏的唯一基准时，也可锁定该旁白主轨。
5. 普通背景音乐、环境声、音效、角色参考音频或临时占位音频不自动视为主锁定音轨，除非用户语义表明它负责驱动生成。
6. 已有一条锁定媒体轨且用户未要求更换时，优先保留；但仍要检查它是否与本次要生成的任务片段范围相交。

有多条音轨时先利用名称、文件名、素材时长、轨道内容和用户描述消歧。例如 `Master Song`、`完整歌曲` 通常优先于 `SFX`、`环境声`。如果仍有两条或更多合理候选，停止生成补丁并询问用户，至少列出每个候选的轨道 ID、名称、文件名和时间范围。不得按轨道顺序、第一条音轨或最长时长擅自决定。

锁定前还要检查：

- 锁定轨至少包含一个与轨道类型一致的媒体片段：audio track 对应 `media_type: "audio"`，video track 对应 `media_type: "video"`；锁定视频原声时还要确认源视频确实包含音轨。
- 锁定媒体片段应与本次每个目标 task segment 的 `[start_frame, end_frame)` 相交；不相交时，先调整时间线或询问用户。
- 作为主音频使用时通常保持 `muted: false`。不要为了“锁定”而修改无关的 solo、音量或轨道编辑锁状态。
- 如果上下文明确不需要保留任何原音频，应确保所有 audio/video track 的 `audio_locked` 为 `false`。

## 公用媒体

`shared_reference` 是任务图片项以及音频/视频片段 `content` 中的布尔字段。当多个上下文任务分段需要使用同一张图片、同一段音频或同一段视频作为参考时，将对应媒体设置为公用媒体；它不要求在时间线上与每个任务片段重叠。

```json
{
  "id": "shared-audio-segment",
  "start_frame": 0,
  "end_frame": 120,
  "content": {
    "media_type": "audio",
    "source_type": "input",
    "file_path": "codex/voice/reference.wav",
    "file_name": "reference.wav",
    "shared_reference": true
  }
}
```

决策规则：

- 用户说“设为公用媒体”“所有上下文分段都参考这张图/这段音频/这个视频”或表达相同语义时，标记其指定媒体；不要只因文件名相同就自动共享。
- 任务图片的标记写在 `content.images[]` 项上，可以有多张公用图片；它们会排在每个任务的私有图片之前，公用和私有图片总数仍最多为 9。
- 音频/视频的标记写在对应媒体片段 `content` 上，同一音频轨或视频轨最多一个；切换时把该轨其他片段显式设为 `false`。
- 公用音频与视频都从源文件开头使用，截到各任务的长度，并排在各任务的时间线参考之前。静音的音频轨与锁定音频的音频轨不提供参考音频；静音视频轨的参考视频不附原声。
- 公用媒体是跨任务参考，不等于时间线原声复用。不要仅因为音频设为公用就同时设置 `audio_locked`；只有用户还要求原样保留音频并用它驱动时间线时，才分别评估 `audio_locked`。
- 若用户既要某段音频/视频作为公用参考，又要它按普通时间线语义输出，应使用独立轨道或片段表达两个角色，并在交付摘要中说明。
- 多个候选无法消歧时，列出媒体项或片段 ID、轨道名称、文件名、时长或帧范围，请用户指定；不要按第一项或最长片段选择。

## 自动编排决策

- 用户给出明确镜头/片段长度时优先采用；否则按素材时长或提示词中的时间信息推导，并说明推导。
- 主体或局部视频替换模式在用户未指定片段长度时，固定按 10 秒连续拆分 task segment，最后一段使用剩余时长。
- “每段 N 秒”意味着连续片段 `[0,N*fps)`、`[N*fps,2N*fps)`……；不要在边界额外加 1 帧。
- 将提示词放入对应 task segment；参考图放入该 task segment 的 `images`；主视频和音频放入各自 media track。
- 对主体替换视频、MV 或其他主音频驱动项目，在完成时间线编排后锁定唯一的 audio/video 轨，并复核它覆盖目标任务范围。
- 默认保留轨道间空隙。只有用户要求紧凑排列时才消除间隙并顺移后续片段。
- 调整已有片段时尽量保留 segment ID；新建片段、轨道、图片项才生成新 UUID。

## MultiTrack Project 参数

- `segment_start_number` 为从 1 开始的任务片段编号；执行逻辑使用 `segment_start_number - 1` 转换为内部索引。
- `segment_count = -1` 表示从起始索引处理到末尾；非负数限制本次任务片段数量。
- `project_save`: `new` 或 `override`。`new` 为重跑的片段另存新版本，旧版本保留；`override` 让重跑的片段取代它目前的版本，旧版本的文件在新版本存好后删除。由用户决定；要改成 `override` 前向用户清楚说明。
- `sampling_mode` 是 DynamicCombo：`single`、`dual`、`selflift`、`passthrough`，选中模式的参数写成 `sampling_mode.名称`。`dual` 有 `use_saved_1st_pass`、`upscale_by`、`upscale_model`、`keep_1st_pass_audio`、`disable_2nd_noise`、`enabled_tiling`（为 `true` 时再有 `sampling_mode.enabled_tiling.tile_count`）；`selflift` 有 `transition_ratio`、`lowres_scale`、`upscale_model`、`enabled_tiling`。只改要改的项：同一模式没写的项保留原值；换模式时，新模式的项用 ComfyUI 的默认值（dual 的 `upscale_model` 默认是本机装的 H3 潜空间放大模型）。`sampling_plan` 的可用预设也由 ComfyUI 检查。
- 编辑器分辨率是一采尺寸；`dual` 不会反算缩小一采。二采宽高分别为 `round(编辑器尺寸 * upscale_by / 32) * 32`，采用 Python `round` 就近对齐，恰好居中时取偶数，不是固定向上对齐。
- `upscale_by` 是 `dual` 的参数，默认 `1.250`，三位小数，步长 `0.001`。两条放大路径及合并导出均使用放大并对齐后的尺寸。例如 `1344 × 768`、倍率 `1.250` 的二采为 `1664 × 960`。若用户指定最终输出尺寸，应同时核对编辑器尺寸与倍率，不能将编辑器尺寸直接当作双采样的最终尺寸。
- 单采样保持编辑器尺寸；`upscale_by = 1.000` 不放大但可二采；纯音频项目（`32 × 32`）不放大。旧版反算缩小尺寸的一采检查点和上下文潜空间应重新生成后再按新规则续跑。

## 补丁 Plan

Plan 只包含实际变更。`editor` 与 `project` 里写设置，名称与 `plan_workflow.py read` 列出的 `settings`、`apply --set` 相同（ComfyUI 存在工作流 `widgets_values_named` 里的名称），选项底下的设置写成 `选项名.设置名`。另外 `node_id` 可省略并由拓扑定位，`editor.track_data` 是完整 TRACK_DATA，`editor.recalculate_total_length: false` 保留原 `total_length`。不要把整份节点或工作流放入 plan。

```json
{
  "editor": {
    "resolution": "width x height (megapixels)",
    "resolution.aspect_ratio": "16:9 (Widescreen)",
    "resolution.megapixels": 0.9,
    "track_data": { "tracks": [], "total_length": 120, "frame_rate": 24 }
  },
  "project": {
    "project_save": "new",
    "segment_start_number": 1,
    "sampling_plan": "medium",
    "sampling_mode": "dual",
    "sampling_mode.upscale_by": 1.25
  }
}
```

`patch_workflow.py` 把设置交给开着的 ComfyUI 照节点定义检查（与 `apply --set` 同一套），所以要连得到 ComfyUI（`--url`，默认照 `config.yaml`）。检查不过时返回码 2，`error` 说明原因：设置不存在、属于没选的选项、超出范围、不是步进的倍数或由连线提供。换选项时 widget 按 ComfyUI 的排法重排，`widgets_values` 与 `widgets_values_named` 一起写，不要手工改数组下标。工作流里两者对不上（旧版或手改过的文件）时拒绝修改，请用户在 ComfyUI 打开后另存。成功时 `settings_changes` 列出每项设置的 `from` 与 `to`。
