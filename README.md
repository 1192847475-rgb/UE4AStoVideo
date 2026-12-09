# AS → MP4 Batch Exporter

把 UE4.26.2 的 Animation Sequence（AS）批量导出成 MP4，用于 Reaper 里做音效设计与时间轴对齐。

- 目标环境：Unreal Engine **4.26.2**（公司定制分支）、Python 3.7（编辑器内）
- 输出：1920×1080 / 60 FPS / H.264 / yuv420p / CRF 18 / 无音轨
- 渲染路线：**SceneCapture2D 逐帧确定性渲染** + FFmpeg 编码（不依赖 MRQ，不创建关卡资产）

## 红线（不可协商）

1. 不修改公司工程任何文件，不产生任何未跟踪文件
2. 不在公司工程执行 `git commit` / `git push`，不改其 Git 配置
3. 不修改原始 AS / Mesh 资源
4. 所有本机路径来自配置，代码中不硬编码

## 当前状态

| 阶段 | 状态 |
|---|---|
| Phase 0 环境检测 | **未开始**（骨架已就绪） |
| Phase 1 单个 AS → MP4 | 未开始 |
| Phase 2 批量导出 | 未开始 |
| Phase 3 稳定性 | 未开始 |

环境实测结论见 `docs/Environment_Report.md`（Phase 0 完成后产出）。

## 目录

```
src/core/          与 UE 无关的通用逻辑（编码、任务队列、路径处理）
src/adapters/ue426/ UE 4.26 相关实现，未来换 UE5 只替换这一层
ui/                外部控制台界面
config/            配置模板（含个人路径的私有值放 settings.local.json，不入库）
scripts/           环境检测、启动脚本
docs/              安装、开发、环境报告
tests/             测试
runtime/           临时 PNG、输出视频、日志（整目录不入库）
```

## 配置

- `config/settings.json`：入库的模板，路径一律留空
- `config/settings.local.json`：本机实际路径，**不入库**
- `config/camera_presets.json`：摄像机预设

## 文档

- `docs/INSTALL.md`（待写）
- `docs/DEVELOPMENT.md`（待写）
- `docs/Environment_Report.md`（Phase 0 产出）
