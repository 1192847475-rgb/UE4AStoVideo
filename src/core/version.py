# -*- coding: utf-8 -*-
"""版本号与更新源：全项目只在这里改一次。

界面、检查更新、打包脚本（build_release.py）、发布脚本（publish_release.py）
都从这里读，避免出现「exe 里写着 V0.4.0、zip 名却是 V0.3.9」这种事。
"""

APP_VERSION = "V0.4.1"          # 界面显示 + 检查更新比对 + zip 命名
APP_NAME = "UE4AStoVideo"

# 更新源：GitHub 仓库（owner/repo）。仓库改名后 GitHub 会给 301，仍然有效。
UPDATE_REPO = "1192847475-rgb/UE4AStoVideo"
# 改名过渡期：老名字也试一遍，谁通就用谁（两个都不到就如实报错）
UPDATE_REPO_ALIASES = ("1192847475-rgb/ASBatchExporter",)
