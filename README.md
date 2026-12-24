# webbuilder-xwl-patch · 技能开发仓库

[![selftest](https://github.com/yfwang0731/skill-webbuilder-xwl-patch/actions/workflows/selftest.yml/badge.svg)](https://github.com/yfwang0731/skill-webbuilder-xwl-patch/actions/workflows/selftest.yml)

本仓库是 **webbuilder-xwl-patch** 技能的**开发仓库**：仓库根放开发资产，
**技能本体在 [`webbuilder-xwl-patch/`](webbuilder-xwl-patch/)**（安装时只装这一层）。

## 仓库导航

| 位置 | 是什么 |
|---|---|
| [`webbuilder-xwl-patch/`](webbuilder-xwl-patch/) | **技能本体（也是安装目录）**：入口 [`SKILL.md`](webbuilder-xwl-patch/SKILL.md)、使用者文档 [`README.md`](webbuilder-xwl-patch/README.md)、`references/`、`examples/`、`scripts/xwl.py`、`scripts/wb_xwl/` |
| [`scripts/selftest.py`](scripts/selftest.py) | **开发自测入口**（运行器在 `tests/runner/`，共享助手在 `tests/support/`，只在源码树里跑） |
| [`tests/write_baselines.py`](tests/write_baselines.py) | 自检基线维护入口（默认只看差异，`--write` 显式更新 `tests/baseline.json`） |
| [`contracts/registry.json`](contracts/registry.json) | **契约登记表**：派生值绑定（ID → 派生函数＋序类型，不存值）与数据契约，由自测判据校验（源码树侧，不进包） |
| [`tests/baseline.json`](tests/baseline.json) | 自检基线（块名等） |
| [`.github/workflows/selftest.yml`](.github/workflows/selftest.yml) | CI：自测 ＋ 安装布局校验 |
| [`LICENSE`](LICENSE) | 许可（MIT）：仓库根正本 |

## 最小用法

```bash
# 开发自测（在 Git 源码仓根执行）
python scripts/selftest.py --require-all

# 无 .git 时单独降级运行（跳过需 git 清单的守卫；与 --require-all 互斥，不得组合）
python scripts/selftest.py --allow-nogit

# 技能的命令行入口
python webbuilder-xwl-patch/scripts/xwl.py --help
```

装到本机、升级与「命令在哪个目录跑」见
[`webbuilder-xwl-patch/references/distribution.md`](webbuilder-xwl-patch/references/distribution.md)。

## 边界

- 本仓库**只放技能开发资产**。技能怎么用、有哪些命令与规则，正本是
  [`webbuilder-xwl-patch/SKILL.md`](webbuilder-xwl-patch/SKILL.md) 与其 `references/` ——
  本文件只作仓库导航，不复制技能正文、不另立第二份说明。
- 仓库根**不放 `SKILL.md`**：安装器会把仓库内容当技能目录，根上出现 `SKILL.md` 会改变安装语义。
