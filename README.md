# StargateNH

StargateNH 是 GT New Horizons 的简体中文汉化改版。译文在 [ParaTranz 项目 13549](https://paratranz.cn/projects/13549) 维护，语言包从 [GitHub Releases](https://github.com/ChromaPIE/StargateNH/releases/tag/zh_CN-latest) 下载。将 ZIP 内容解压到整合包实例目录。

## 同步与发布

[StargateNH daily translation pack](https://github.com/ChromaPIE/StargateNH/actions/workflows/daily-schedule.yml) 每天比较上游英文快照，并从 ParaTranz 导出简中语言包。导出按 `daily-history` 的文件名、词条键和英文匹配，包含任务书、GregTech、GuideNH 和 Markdown 机器提示。发布用 `zh_CN-latest` 标签和 `StargateNH-zh_CN.zip`。

上游英文有变化时，工作流上传 `upstream-english-review`，其中包含候选快照、上游提交 SHA 和变动文件清单。确认后，用候选快照更新 `master` 的 `daily-history`，再手动运行工作流并启用 `sync_sources`。同步会保留英文一致的译文，更新或移除词条前将旧译备份到 ParaTranz 的 `_旧版待复核` 目录。项目使用仓库的 Actions Secret `PARATRANZ_TOKEN`。
