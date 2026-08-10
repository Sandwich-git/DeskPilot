# DeskPilot Profile 社区注册表运维手册

> **定位**：`deskpilot-profiles` 独立仓库的管理与运维指南。
> **上游**：社区共建实施方案（→[18_SoftwareProfile社区共建实施方案](./18_SoftwareProfile社区共建实施方案.md)）
> **版本**：v1.0 | 2026-08-08 | 状态：**方案稿**

---

## 1. 仓库结构

```
github.com/<org>/deskpilot-profiles/
├── manifest.json                        # 全局索引（CI 自动生成，勿手动编辑）
├── profiles/
│   ├── notepad/
│   │   └── notepad_3.json              # process_name + revision
│   ├── photoshop/
│   │   └── photoshop_1.json
│   └── ptrade/
│       └── ptrade_2.json
├── contributors.json                    # 贡献者注册表（Phase 2）
└── .github/workflows/
    ├── validate.yml                     # PR 提交时自动校验
    └── publish.yml                      # 合并到 main 时自动更新 manifest
```

## 2. manifest.json 格式

```json
[
  {
    "process_name": "notepad.exe",
    "app_name": "Notepad",
    "schema_version": "1.3",
    "layout_version": "1.0",
    "profile_revision": 3,
    "sha256": "abc123...",
    "size": 4096,
    "completeness": 0.85,
    "uia_coverage": "high",
    "filename": "notepad/notepad_3.json",
    "uploaded_at": "2026-08-08T12:00:00",
    "download_count": 42,
    "app_version": "",
    "os_version": "",
    "compatible_os": []
  }
]
```

**字段说明**：

| 字段 | 类型 | 说明 |
|------|------|------|
| `process_name` | str | 主键（进程名，C06 口径） |
| `app_name` | str | 应用显示名 |
| `schema_version` | str | Profile schema 版本（major 一致即兼容） |
| `profile_revision` | int | 内容版本（同进程名递增） |
| `sha256` | str | Profile 文件 SHA-256 摘要 |
| `completeness` | float | 覆盖度评分（0-1） |
| `app_version` | str | 应用版本（如 "V7.2"、"Win11"） |
| `compatible_os` | list | 兼容 OS 列表（空=不限） |

## 3. Maintainer Review 清单

合并 PR 前，Maintainer 需确认：

- [ ] CI 全部通过（Schema + 隐私 + 安全 + 冒烟 + 重复）
- [ ] `completeness ≥ 0.3`（低质量 Profile 不应入库）
- [ ] 目标应用真实可用（非虚构软件名）
- [ ] 快捷键描述准确（非随机填写）
- [ ] 无残留敏感信息（人工复核 CI 未覆盖的边界情况）
- [ ] 贡献者沟通顺畅（如有问题已反馈修改）

## 4. 紧急回滚流程

### 4.1 单个 Profile 回滚

```bash
# 1. 从 profiles/ 删除问题文件
git rm profiles/<app>/<file>.json

# 2. 重新生成 manifest
python -c "..."  # publish.yml 中的 rebuild 逻辑

# 3. 提交并推送
git commit -m "revert: 回滚 <app> Profile（原因：xxx）"
git push
```

### 4.2 批量回滚

```bash
# 回滚到指定 commit 前的状态
git revert --no-commit <bad_merge_commit>..HEAD
git commit -m "revert: 批量回滚（原因：xxx）"
git push
```

### 4.3 已下载方的失效机制

manifest 更新后，客户端下次 `search()` 自动获取最新索引。
问题 Profile 从 manifest 移除后，新请求不再命中；已缓存到 L2 的旧文件在 TTL 过期后自动清除。
如需立即失效，客户端可手动清除 `~/.deskpilot/profiles/` 缓存。

## 5. 贡献者封禁策略

| 行为 | 处置 |
|------|------|
| 首次提交低质量 Profile | CI 拒绝 + 反馈改进建议 |
| 多次提交低质量 | Maintainer 人工沟通 |
| 恶意 Profile（注入危险快捷键） | 立即封禁 + 回滚所有贡献 + GitHub 举报 |
| 隐私泄露（故意包含敏感信息） | 立即封禁 + 安全评估影响范围 |

## 6. 配置项速查

客户端通过环境变量配置注册表后端：

| 环境变量 | 默认值 | 说明 |
|----------|--------|------|
| `DESKPILOT_REGISTRY_BACKEND` | `local` | `local` / `github` / `http` |
| `DESKPILOT_REGISTRY_GITHUB_REPO` | `Sandwich-git/DeskPilot-profiles` | GitHub 注册表仓库 |
| `DESKPILOT_REGISTRY_MANIFEST_CACHE_TTL` | `3600` | manifest 缓存 TTL（秒） |
| `DESKPILOT_REGISTRY_ENABLED` | `true` | 是否启用 L3 远程层 |
| `DESKPILOT_REMOTE_PROFILE_MAX_ELEMENTS` | `10000` | 远程 Profile 元素上限 |
