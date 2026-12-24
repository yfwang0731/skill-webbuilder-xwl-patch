"""自测块显式注册表（不加载任何测试套件即可读取块名与顺序）。"""
from __future__ import annotations

BLOCK_IDS: tuple[str, ...] = (
    "basics",
    "params_paths",
    "itemids",
    "patch_contract",
    "subcommands",
    "new_guards",
    "docs",
    "platform",
    "write_failures",
    "edit_eol",
    "eol_and_guards",
    "diffguard",
    "bc_contract",
)

FAST_SKIP: tuple[str, ...] = ("diffguard", "eol_and_guards")
COMPLETION_STATES: tuple[str, ...] = ("通过", "失败", "未完成", "不适用", "未选择")

BLOCK_SUBCHECKS: dict[str, tuple[tuple[str, str], ...]] = {
    "basics": (("block", "basics 整块"),),
    "params_paths": (("block", "params_paths 整块"),),
    "itemids": (("block", "itemids 整块"),),
    "patch_contract": (
        ("block", "patch_contract 整块"),
        ("js.bc19_strreplace", "patch_contract 的 strReplace bc19 JS 校验基线"),
    ),
    "subcommands": (
        ("block", "subcommands 整块"),
        ("chain.tail", "subcommands 尾段"),
    ),
    "new_guards": (
        ("block", "new_guards 整块"),
        ("js.71", "new_guards 的 deterministic_sorted_iteration JS 档"),
    ),
    "docs": (
        ("block", "docs 整块"),
        ("git.chron", "docs 编年守卫"),
        ("git.dist", "docs 分发面自包含"),
        ("git.contract_scan", "docs 契约扫描 git 清单"),
    ),
    "platform": (
        ("block", "platform 整块"),
        ("js.node_check_many", "platform 的 node_check_many"),
    ),
    "write_failures": (
        ("block", "write_failures 整块"),
        ("js.write_gate", "write_failures 的写前 JS 门禁"),
        ("js.write_post", "write_failures 的写后 JS 采集"),
        ("js.write_fault", "write_failures 的写后 node 故障"),
    ),
    "edit_eol": (
        ("block", "edit_eol 整块"),
        ("js.edit_singleline", "edit_eol 的普通单行替换 JS 校验"),
    ),
    "eol_and_guards": (("block", "eol_and_guards 整块"),),
    "diffguard": (
        ("block", "diffguard 整块"),
        ("repo", "diffguard 临时仓库与压平断言"),
    ),
    "bc_contract": (
        ("block", "bc_contract 整块"),
        ("js.bc19_clean", "bc_contract 的干净 patch bc19 JS 校验基线"),
    ),
}

# 必需 Git 子检查：取不到清单时一律记「未完成」（--allow-nogit 仅影响退出码），
# 不得标为「不适用」冒充完整通过。
REQUIRED_GIT_SUBCHECKS: tuple[str, ...] = ("git.chron", "git.dist", "git.contract_scan")

BLOCK_PRECONDITIONS: dict[str, object] = {}

BLOCK_SUITE_FILES: dict[str, tuple[str, str]] = {
    "basics": ("basics", "_check_basics"),
    "params_paths": ("params_paths", "_check_params_paths"),
    "itemids": ("itemids", "_check_itemids"),
    "patch_contract": ("patch_contract", "_check_patch_contract"),
    "subcommands": ("subcommands", "_check_subcommands"),
    "new_guards": ("new_guards", "_check_new_guards"),
    "docs": ("docs_suite", "_check_docs"),
    "platform": ("platform", "_check_platform"),
    "write_failures": ("write_failures", "_check_write_failures"),
    "edit_eol": ("edit_eol", "_check_edit_eol"),
    "eol_and_guards": ("eol_and_guards", "_check_eol_and_guards"),
    "diffguard": ("diffguard", "_check_diffguard"),
    "bc_contract": ("bc_contract", "_check_bc_contract"),
}
