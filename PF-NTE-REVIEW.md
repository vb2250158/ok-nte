# PF-NTE 独立问题审查与离线修复

基线: `yeyu-local-20261028`, `bef67aef1e33de358bdba03f90ac162986d45aea`。
交付分支: `qa/partial-failure-20261028`。仅供主 Agent 集成, 不更新原分支。

## 逐问题结论

1. **注册歧义拒绝正确, 不放宽。** 基线 `DailyRoutineTask.py:319-334`
   按精确类型筛选, 多实例抛 ValueError。`10753c7` 引入此行为以修复
   SDK isinstance 查找错误选中子类, 导致 hunter 与 continuation 合约混淆。
   反证: 既有 `TestDailyRoutineExactRegistry.py` 明确要求重复注册拒绝,
   缺失及同名异类不代替有效实例。因此不能取首项或回退 SDK 查找。
   修复仅将该异常细分为 ValueError 子类, 保留错误码与直接调用的拒绝语义。
2. **预检扩散成立。** 基线 `do_run:399` 在逐项执行边界前列表推导解析所有已选项,
   单个歧义直接使前后正常项均未执行。已有 `_execute_routine_item:418-444`
   本可将单项异常记入 failed。最小修复在预检只略过专用歧义异常,
   继续检查其他有效项是否活动; 正式执行仍重新严格解析, 由原失败路径留痕。
   反证: 不能移除全批活动预检, 否则可能重入已排队任务; 回归证明有效后项正在运行时
   不执行任何子任务。非局部注册读取错误、鉴权错误与取消均直接传播。
3. **报告再次解析扩散成立。** 基线 `_task_display_name:498-502` 再查注册表,
   对 failed 或 skipped 中的歧义项再次抛错。该报告路径随历史报告改进
   `17a4ff3` 保留, 早于精确注册拒绝的引入。修复只对已知歧义返回原 task ID,
   不编造名称/成功状态, 不吞其他错误; 原 failed 状态及总体 False 保持。

## 调用链与边界

`src/config.py:196` 注册 DailyRoutineTask; 标准控制器启动 routine 后,
`run -> do_run -> normalize_items -> 活动预检 -> _execute_routine_item ->
_run_routine_task -> _active_task_context -> child.do_run -> _print_result`。
UI 与 selected_routine_tasks 也使用 task_for_id, 本次不改这些入口的拒绝规则。
`22b1c6e` 的 hunter 安全硬停 latch、TaskDisabledException 的传播、自然体力
reservation 门槛、精确类型身份、配置恢复及资源上下文均未修改。
没有新增鉴权、网络、文件持久化或事务逻辑; 不将鉴权/原子失败归类为注册歧义。
原有子任务通用 Exception 处理保留, 不宣称已扩大修复其语义。

## 证据与限制

- 已查目标源码、调用者、注册配置、相关既有测试、Git 关键历史与本地 docs/tests
  关键词; 没有找到本问题的额外本地说明。设计动机除提交差异所示外不推定。
- 本轮工具没有子 Agent 派发能力, 因此逐项顺序复核, **未完成独立多 Agent 复核**。
- 未访问外部 Issue/PR、沟通系统、生产运行日志或凭据; 不据此声称真实游戏已复现。
- 新测试通过 AST 编译真实目标类/函数与报告常量, 仅替换基类、场景及外部副作用,
  使用纯内存注册实例; 不导入 SDK、GUI、OCR, 不启动游戏或 Manager。
  此为编排边界离线回归, 不替代真实 SDK 集成或游戏验收。
- 相同测试在未修复基线出现 4 errors, 分别覆盖预检及报告扩散; 修复后
  10 tests 全通过, 包括正常-坏-正常、活动任务、取消/硬停、权限/整次读取失败、
  缺失/禁用任务、子任务中途失败及上下文恢复。分页不适用。
- 改前源码备份及 SHA256、基线、红绿测试输出与安全扫描输出保存在任务指定验证目录。
  无 GUI/OCR/游戏/Manager/运行队列访问, 不修改原工作区文件、不 push、不删除 worktree。
