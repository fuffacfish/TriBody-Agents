# 本地业务备份与恢复

在仓库根目录运行。命令默认输出 JSON，失败返回非零。全局 `--data-dir` 优先于 `TRIBODY_HOME`，两者均未指定时使用仓库的 data。

```powershell
python -m tribody backup status
python -m tribody backup create
python -m tribody backup list
python -m tribody backup verify latest
python -m tribody backup restore latest --to D:\TriBody-Restore-01
python -m tribody --data-dir D:\TriBody-Restore-01 backup status
```

可将 latest 换成 list 返回的快照号。正式 data 对应仓库同级的 `Backups/TriBody-State/<路径摘要>`，其他实例使用各自数据目录内的 `.tribody-state/<路径摘要>`。路径摘要由规范化的数据目录绝对路径计算。并列仓库各自判断当日是否已备份，latest 仅指当前实例的最新快照。旧版未分实例的快照和原有 data/backups 保持不动，不自动迁移或读取。只用本机私有磁盘，Windows 请确保父目录仅授权本人访问。快照未加密，勿提交、共享或公开。

正式监工台启动时和跨本地日期后的首次轮询时执行每日任务。每五分钟轮询一次。当天已有快照时，先校验当天最新清单及其全部对象，完整才跳过。清单损坏或对象缺失时，从当前数据尝试补建新快照，保留原件。若必须复用的对象已损坏，返回 corrupt_object，不覆盖对象。任务失败后下次轮询重试。当天成功或校验通过后，只检查日期，不重复计算摘要。此后发生的损坏可用 `backup verify latest` 主动检查，同日重启也会重新校验。跨日后只处理新日期。演示启动和执行子进程跳过。

status 显示最近快照、最近创建错误和满 30 天的快照，目录或锁不可用时另查服务控制台。备份模块导入失败时，备份命令返回 backup_unavailable，普通命令仍可使用。服务无法启动备份调度时输出 scheduler_unavailable 并继续运行。只列过期项，不自动清理。对象按 SHA-256 共享，勿单独删除。写入期间发现变化会放弃发布，重要备份前请暂停其他写入。

数据目录不存在或筛选后没有可备份文件时，创建返回 `missing_data`，不发布快照，也不占用当天名额。旧快照的文件清单为空时，校验返回 `invalid_manifest`，每日任务仍可补建。

receipts、runs 和 deliveries 按名称排除常见凭据、账号、令牌及私钥文件，例如 credentials.json、accounts.json、key.review、client-secret.json、access_token.txt 和 id_ecdsa。交付目录名也适用。旧清单含这些路径时拒绝恢复。根目录用量统计 tokens.json 仍在白名单内。

这三个目录中的文件在写入对象前和校验时都会检查常见私钥头、密码和 API 密钥赋值、部分令牌格式。命中时整次操作返回 `sensitive_content`，不显示正文。请在本机检查源文件后重试。正常 SHA-256 摘要和模型名不会仅因长度被拒绝，文件按原始字节恢复。检查按 UTF-8 文本匹配，示例代码也可能触发，无法可靠识别其他编码、压缩包、混淆内容或未知格式的凭据。

范围包括 tasks.json（含交接）、memory 下的 projects.json 和 lessons.jsonl、user_prefs.md、config.json、advisor.json、advisor-gates.jsonl、acceptance_preferences.json、decisions.json、dispatches.jsonl、scheduler.jsonl（调度记录）、tokens.json（本地累计用量统计，不含凭据）、receipts/*.json、runs/*.review 和 deliveries 下的交付副本。项目登记信息和交付副本不能替代项目原件，项目原件不纳入备份。排除原始运行记录、日志、实时额度等缓存、其他备份、凭据文件、Git 及自定义外部回执。配置含敏感字段或疑似密钥时整次拒绝并返回 sensitive_config，不读取外部凭据。仅对 `_handover.history[]` 中 confirm 或 cancel 的 digest 字段作例外处理，要求紧邻的上一条为 prepare 且重算摘要完全一致。其他字段照常检查，配置按原始字节保存和恢复。检测有局限，业务正文和交付内容仍需按私密资料管理。

恢复会先校验清单和全部对象。目标须是已有父目录下的全新目录，禁止原数据树、备份树、链接、重解析点和路径穿越。Windows 在目标同级独占创建 `.tribody-restore-*` 临时目录，写完并逐文件校验后用 `os.rename` 发布。若目标已被创建，发布失败并保留已有数据。失败可能留下含私密资料的临时目录。非 Windows 系统直接排他创建目标目录和文件，失败可能留下部分新文件，请换新目录重试。

恢复不会覆盖、删除、切换实例或改写绝对路径。先核对项目登记、路径、版本与回执，再按[维护手册](maintenance.md)人工处理。摘要可发现损坏，不能证明来源可信。同盘备份无法防止磁盘损坏。
