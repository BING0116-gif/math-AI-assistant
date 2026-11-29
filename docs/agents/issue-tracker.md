# Issue tracker: Local Markdown

项目需求和任务使用 `.scratch/` 下的 Markdown 文件管理。

- 每个功能使用 `.scratch/<feature-slug>/`。
- 需求文档使用 `.scratch/<feature-slug>/spec.md`。
- 每个实现任务单独保存为 `.scratch/<feature-slug>/issues/<NN>-<slug>.md`，从 `01` 开始编号。
- 在任务文件顶部附近使用 `Status:` 记录分类状态；状态名称见 `triage-labels.md`。
- 在文件末尾的 `## Comments` 下追加讨论记录。
- 技能要求发布任务时，创建相应的本地文件；要求读取任务时，读取指定路径或编号对应的文件。

## Wayfinding

- 地图文件：`.scratch/<effort>/map.md`。
- 子任务：`.scratch/<effort>/issues/NN-<slug>.md`；使用 `Type:` 记录类型，使用 `Status:` 记录 `claimed` 或 `resolved`。
- 依赖写在顶部附近：`Blocked by: NN, NN`；所有依赖任务均为 `resolved` 后才算解除阻塞。
- 按编号选择尚未认领且未阻塞的任务；开始工作前将状态设为 `claimed`。
- 完成时在 `## Answer` 下记录结果，将状态设为 `resolved`，并在地图的 Decisions-so-far 中追加上下文指针。
