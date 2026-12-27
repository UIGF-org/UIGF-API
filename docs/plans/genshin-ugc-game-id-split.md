# UIGF API 原神数据包拆分计划

UIGF API 将把原神相关数据拆成三个可下载的数据包。`genshin` 只包含原神本体角色和武器，`ugc` 只包含千星奇遇，`genshinfull` 包含两者。刷新入口继续使用 `genshin`，一次抓取并更新三套数据。

## In scope

- 增加 `ugc` 与 `genshinfull` 两个稳定 game ID，保留现有 `genshin`、`starrail`、`zzz` ID。
- 将 Snap.Metadata 中的 `Weapon.json` 与角色数据归入 `genshin`，将 `BeyondItem.json` 归入 `ugc`，并生成 `genshinfull` 联合集合。
- 让翻译、反查、识别、字典下载和校验和路由识别三个原神数据包。
- 保持 `/refresh/genshin` 作为原神刷新入口。一次刷新共享同一个 Snap.Metadata ZIP 下载，原子更新 `genshin`、`ugc`、`genshinfull` 三个数据库分区、字典目录、校验和与 Redis 缓存。
- 让管理端只把 `genshin` 作为原神刷新项，界面说明一次刷新会同步三套原神数据包。
- 更新 API 契约、数据抓取、发布事务、迁移说明和回归测试。

## Current findings

- `api_config.py` 当前只登记 `genshin: 1`、`starrail: 2`、`zzz: 3`，`db/schemas.py` 的 `TranslateRequest.game` 也只允许这三个值。
- `fetcher.py` 当前把 `Weapon.json`、`BeyondItem.json` 和 `Avatar/*` 合并为一个 `genshin` 结果，`fetch_genshin_impact_update()` 只返回这一套完整数据。
- `main.py` 的翻译、识别、字典和 MD5 路由依赖 `game_name_id_map`。刷新逻辑目前一次只处理一个 game ID，管理端游戏列表也直接遍历这张映射表。
- `dict/genshin` 和线上 `game_id=1` 现有数据已经包含 BeyondItem。代码部署后必须执行一次 `/refresh/genshin`，把 `game_id=1` 重建为本体数据，并同时创建 `game_id=4` 与 `game_id=5`。
- 数据库表结构已经使用 `(game_id, item_id)` 复合主键，因此新增数据分区无需改变表结构。Redis 缓存、翻译缓存、字典文件和 MD5 缓存均按 game ID 隔离。

## Decisions

### Game IDs

保留现有数值并追加新值。此分配已确认。

- `genshin` → `1`
- `starrail` → `2`
- `zzz` → `3`
- `ugc` → `4`
- `genshinfull` → `5`

### Data source boundary

按现有三类 Snap.Metadata 文件拆分。此范围已确认。

- `genshin` 使用 `Weapon.json` 与 `Avatar/*`。
- `ugc` 使用 `BeyondItem.json`。
- `genshinfull` 使用前两者的并集。

### Data extraction

一次下载和解压 Snap.Metadata ZIP，逐语言读取三类文件，生成三个结果。抓取层返回按数据包名称分组的结果，使刷新逻辑复用同一份来源数据。

如果同一个 item ID 同时出现在本体和 UGC 数据中，抓取阶段在发布前报错并中止本次刷新。这样可以避免组合包把两个来源静默覆盖成一个条目。

```mermaid
flowchart TD
    A[Snap.Metadata ZIP] --> B[一次下载与解压]
    B --> C[Weapon.json + Avatar/*]
    B --> D[BeyondItem.json]
    C --> E[genshin game_id 1]
    D --> F[ugc game_id 4]
    C --> G[genshinfull game_id 5]
    D --> G
    E --> H[翻译 / 字典 / MD5]
    F --> H
    G --> H
```

### Refresh and publication

`/refresh/genshin` 保持现有鉴权和后台任务契约。刷新任务完成一次抓取后，为三个数据包分别构建语言字典、`all.json` 和 `md5.json`。数据库事务提交前先推进三套 Redis 缓存命名空间，任一套无法失效时终止刷新并恢复已替换的文件。事务提交后再重建三套缓存，旧 generation 不会重新成为活跃读取命名空间，缓存重建失败会在刷新结果中报告。

刷新日志的总条目数使用 `genshinfull` 的唯一条目数，分包条目数单独记录，避免组合包中的本体条目被重复计入总数。

`/refresh/starrail` 和 `/refresh/zzz` 维持现有单游戏刷新流程。`ugc` 与 `genshinfull` 只作为读取数据包，不作为独立刷新入口。

### Read routes and administration

读取路由继续由完整的 `game_name_id_map` 校验。刷新路由和管理端使用单独的可刷新游戏集合，避免把 `ugc`、`genshinfull` 显示为可独立刷新的游戏。分别查询 `/md5/genshin`、`/md5/ugc` 和 `/md5/genshinfull`，管理端统计覆盖新增数据包。

## Implementation plan

1. **扩展 API 契约和游戏集合**
   - 在 `api_config.py` 追加 `ugc=4` 与 `genshinfull=5`。
   - 在 `db/schemas.py` 扩展 `TranslateRequest.game`。
   - 增加只包含 `genshin`、`starrail`、`zzz` 的可刷新游戏集合，并让刷新路由和管理端使用它。
   - 验证未知 ID 仍返回现有错误，三个新 ID 能进入读取路由。

2. **拆分 Snap.Metadata 抓取结果**
   - 将当前合并读取逻辑拆成本体集合和 UGC 集合。
   - 保持一次 ZIP 下载和一次语言遍历，构造 `genshin`、`ugc`、`genshinfull` 三份结果。
   - 增加来源条目冲突检查和独立的抓取单元测试。

3. **重构原神刷新发布流程**
   - 让 `force_refresh_local_data("genshin", ...)` 接收三份结果并共同生成三套发布文件。
   - 在一个数据库事务中清理和插入 game ID 1、4、5。
   - 让文件发布、数据库提交、内存翻译缓存、Redis generation 和 Redis 数据缓存保持一致，任一步骤失败时整体回滚。
   - 保持 Star Rail 与 Zenless Zone Zero 的现有刷新路径。

4. **更新读取接口和管理端**
   - 验证三个 game ID 在翻译、反查、识别、字典和 MD5 路由中的行为。
   - 让管理端只显示可刷新的游戏，并在原神条目中说明会同步三个数据包。
   - 更新 README、接口示例和运维说明。

5. **执行一次数据迁移刷新**
   - 部署代码后调用一次 `/refresh/genshin`。
   - 验证旧的 `dict/genshin` 和 `game_id=1` 数据不再含 BeyondItem。
   - 验证 `dict/ugc` 和 `game_id=4` 只含 BeyondItem，`dict/genshinfull` 和 `game_id=5` 同时包含两类条目。
   - 检查三套 MD5、数据库行数、Redis generation 和缓存内容。

## Verification

- 抓取单元测试确认本体结果不含 BeyondItem，`ugc` 只含 BeyondItem，`genshinfull` 同时含两者，且三者共享一次 ZIP 读取路径。
- API 契约测试确认三个新 ID 可用于翻译、反查、识别、字典和 MD5，`ugc` 与 `genshinfull` 不作为独立刷新入口。
- 刷新测试确认 `/refresh/genshin` 一次更新三个数据库分区、三套字典和三组缓存，并在任一发布步骤失败时整体回滚。
- 迁移验收确认刷新前的 `dict/genshin` 与 game_id=1 中的 BeyondItem 被清除，`ugc` 只含千星奇遇条目，`genshinfull` 同时包含两类条目。
- 运行仓库现有测试、格式化和 lint 检查，并在目标部署环境执行一次受控的 `genshin` 刷新后检查字典、MD5、数据库和 Redis 命名空间。
