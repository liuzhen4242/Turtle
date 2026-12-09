# Named Views 原生镜头动画导出

脚本：`exportNamedViewsMp4.py`。面向 Windows Rhino 8.5+，使用 Rhino 8 的 Python 3。

## 使用

1. 在 Rhino 中激活要截图的模型视口，调整窗口大小、显示模式和构图。
2. 可先在 Named Views 面板中多选要用的视图；运行脚本后也可以重新选择。
3. 用 `ScriptEditor` 打开并运行脚本。选择至少两个视图，然后在排序窗口中按播放顺序排列，每行一个名称。第一行是起点。
4. 选择与面板中 **Animation Settings** 相同的 Constant time / Constant speed，并填写相同的帧数 / 每帧距离、帧间延迟。本脚本没有自动读取面板中的这些参数，也不会修改它们。
5. 节奏默认选“保留原生预览实测节奏”。也可指定固定帧率，但这会改变动画的播放速度。终点停留默认 0 秒。
6. 编码默认选高质量 H.264。需要像素无损时可选 RGB 无损，文件更大且部分播放器不支持。
7. 选择输出位置。脚本先运行各段原生过渡并采样，再提示 `Export` / `Preview` / `Cancel`。可先用 `Preview` 重放镜头，确认后 `Export`。
8. 运行期间保持视口尺寸不变。截图、预览和编码阶段可用 Esc 取消；原生采样阶段的 Esc 由 Rhino 处理，脚本会检查返回结果和采样量。

完成或出错后都会尝试恢复原来的相机、目标点、构造平面、显示模式、网格和当前视口的裁剪平面启用状态。不会删除或覆盖 Named Views。

## 输出

每次在所选位置下创建独立的 `NamedViews_...` 文件夹：

- `animation.mp4`：成功合成的视频。
- `frames/frame_000000.png` 等：全部原始截图。
- `capture.json`：动画参数、逐段绘制事件数、镜头状态、每帧时长和完成状态。
- `frames.ffconcat`：FFmpeg 使用的帧序列与时长。
- `ffmpeg.log`：编码日志。
- `animation.partial.mp4`：只有编码中断或失败时才可能留下，不能视为完整输出。

MP4 保留可变帧时长，以毫秒为时间基准；末尾添加一个与末帧相同的 1ms 副本来正确表达停留。普通 H.264 模式在右侧或下侧最多补 1 像素黑边以满足偶数尺寸要求，不缩放或裁剪截图。RGB 无损模式保留原图尺寸，已用奇数尺寸 PNG 验证解码后的 RGB 像素完全一致。

## 一致性的范围

本脚本调用 Rhino 自己的 `RestoreAnimatedConstantTime` / `RestoreAnimatedConstantSpeed`，在 `DisplayPipeline.DrawForeground` 中复制实际绘制所用的完整 `ViewportInfo`，包括相机、旋转方向、目标点、投影和视锥。截图阶段逐个恢复这些状态，没有重新计算或平滑镜头路径。

“实测节奏”记录本次原生采样的时间，包含当前模型重绘时间和采样开销，不会照搬之前某次手动切换的实际耗时。`Preview` 重放也受当前重绘速度影响；模型很重时，实时预览可能赶不上已记录的时间表，视频仍按时间表播放。

截图是 `ViewCapture` 重新绘制的视口内容，不是屏幕像素录制。动态显示降级、第三方显示管线和有损色彩编码都可能使画面与手动切换时的屏幕像素不同。因此不能在实际模型测试前声称“完全一致”。绘制事件少于预期、只得到起终点或视口尺寸改变时，脚本会停止，保留报告，不自动改用插值。

第一版暂不支持 Layout 页面、锁定的相机、Linked viewports，以及 Raytraced 等渐进式实时渲染。使用普通着色、渲染、技术等显示模式。Named Views 中也不要启用渐进式渲染模式。

## FFmpeg 与部署

脚本按顺序查找同目录下 `.tools/ffmpeg.exe`、同目录 `ffmpeg.exe`、系统 PATH 中的 FFmpeg，最后允许手动定位。

项目中准备了一个便携式 FFmpeg 7.1，不安装到系统。部署时需一并复制 `exportNamedViewsMp4.py` 和 `.tools/ffmpeg.exe` 到 Rhino scripts 目录中的同样位置。

## 验证

在项目根目录执行 `./tests/test_exportNamedViewsMp4.ps1`。测试需要本机 Python、Pillow 和 `.tools/ffmpeg.exe`；Rhino 内运行脚本不需要 Pillow。

已核对本机 Rhino 8.35 的托管接口；离线测试覆盖采样事件过滤和退订、原生异常、采样缺帧、窗口尺寸变化、时间戳舍入、真实 MP4 编解码、末帧时长、取消编码的子进程清理、中文路径、奇数尺寸和 RGB 无损像素。

离线测试不等于 Rhino 场景端到端验证。请先选择两个有明显转向和变焦差异的 Named Views，使用与面板相同的动画参数运行，对照原生切换与 `Preview`、输出视频，确认当前模型及显示模式下的效果。

接口参考：[NamedViewTable](https://developer.rhino3d.com/api/rhinocommon/type/rhino.docobjects.tables.namedviewtable/)、[DisplayPipeline](https://developer.rhino3d.com/api/rhinocommon/type/rhino.display.displaypipeline/)。
