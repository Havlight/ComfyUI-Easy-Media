# 动作转移与人物替换（Motion Transfer / Character Swap）

用来源影片（`<Video 1>`）驱动动作与节奏，并结合一张或多张参考图（`<Picture N>`）完成人物替换、动作转移、换装、换景或整片画风重绘。

## 1. 适用时机

- **原位换角（Character Swap）**：保留来源影片的动作、构图、机位与场景，只替换主角（或指定人物）。
- **动作转移（Motion Transfer）**：沿用来源影片的表演与动作节奏，同时按参考图更换人物、服装、道具或场景。
- **保动作转风格**：保留原片动作，叠动画或写实等画风模块（如 `modules/style-2d-anime.md`）重绘。

## 2. 素材分工

不要默认“必须 1 张人物图 + 1 张背景图”：图片数量不等于人数，由提示词明确分配每张素材的职责。

| 要素 | 默认来源 | 说明 |
|---|---|---|
| 动作、姿态、表情节奏、镜头 | `<Video 1>`（锁定视频轨） | 来源视频提供表演与机位，静态参考图的姿势不会取代视频动作 |
| 人物身分、五官、发型、体态 | `<Picture N>` | 可用多张图共同描述同一人的不同角度，在提示词写明同属一人 |
| 服装、道具、新场景 | `<Picture N>` 或 `<Video 1>` | 不写换景就保留原片场景；要换衣／换景必须明确指派对应 `<Picture N>` |
| 声音 | 视频原声／锁定音频／重生成 | 默认沿用锁定视频原声；另锁音频轨则优先音频轨；要重配声音给视频轨设 `"soundtrack": "reference"` |

## 3. 工作流设定

- **锁定视频轨**：将来源视频放上视频轨并设 `"audio_locked": true`（固定成为 `<Video 1>`）。
  - 注意：**锁定视频轨只保证送入精确时间窗的素材（素材时间对齐），不等于模型一定逐帧精准跟拍（模型动作对齐）**。若实测动作慢半拍或漂移，才需搭配 TARA-H3 等时序对齐节点。
- **任务 `mode`**：依是否直接编辑原片决定——原位换角或局部编辑用 `edit`，较大幅度重构场景／多元素参考用 `ref`（两者底层走同一条原生 `reference` 管线）。
- **接续方式**：锁定范围的第一段用 `shot`，后续连续段用 `context_drift`（接续段实际会额外读取前 39 帧上下文，来源视频必须完整覆盖到前 39 帧）。
- **LoRA 与节点查表**：先跑 `plan_workflow.py loras` 查看 `output/easy_media/loras.md` 中的推荐强度、阶段、触发词、推荐片长与节点冲突。`EasyMultiTrackProject` 目前仅直接兼容**原生 `<Video 1>` 路线**的 LoRA（如 Akatz v1.5、TARA 路线）；`MiniMaxH3AddGuide`（Guide Latents）类 LoRA 暂不兼容。

## 4. 提示词原则

仍以 [prompts/ref.md](prompts/ref.md) 为基础结构；可参考 [camera.md](camera.md) 理解景别术语，但**镜位与运镜以 `<Video 1>` 为优先**，避免另写与来源影片冲突的推拉环绕或重抄整间房间。

- **明确划分保留项与替换项**：写清哪些属性取自 `<Picture N>`（身分、五官、发色、体型、服装），哪些保持 `<Video 1>` 原样（动作、手势、视线、表情、构图、光线与背景）。
- **多人不靠画面左右硬绑定**：改用外观、衣着或动作特征指明替换 `<Video 1>` 中的哪一位表演者（避免人物交叉走位、转身或晚入画时认错）。
- **示例 A（单人原位换角，如 Akatz v1.5）**：
  ```text
  Replace the main performer in <Video 1> with the character shown in <Picture 1>. Keep the face, hair, body proportions, and appearance from <Picture 1>. Follow the exact body pose, arm and hand movements, head rotation, gaze, facial expression, camera framing, lighting, and background of <Video 1>.
  ```
- **示例 B（多图动作转移：人物 + 服装／新场景）**：
  ```text
  Transfer the performance and motion of the dancer wearing the black jacket in <Video 1> to <Subject 1> from <Picture 1>, wearing the outfit in <Picture 2>. Keep the exact timing, choreography, head angle, and camera framing of <Video 1>, while placing <Subject 1> in the setting shown in <Picture 3>.
  ```

## 5. 常见问题排查

- **动作漂移／慢半拍**：先确认来源视频为 24 fps 且完整覆盖含 39 帧上下文的窗口；单段过长时先缩短为单段短测（约 4.5–5 秒、固定 seed），若仍掉拍再考虑加挂 TARA-H3 时序对齐。
- **原人物五官或服装残留**：确认没有把原人物的外貌特征写进提示词；检查是否挂载了适配的换角／动作转移 LoRA，并核对 `loras.md` 的建议强度与底模相容性。
- **多人身分混淆**：撤掉未出场角色的参考图，并在提示词里用服装／发型特征一一对应 `<Video 1>` 中的人物与 `<Picture N>`。
