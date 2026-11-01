# 测量资料、平差与 Surpac 成果

用户可以提供测点 CSV 和观测表，让 Agent 识别字段、核对单位、执行计算，再在 Surpac 中生成分层成果。测点表常见的 PNEZD 顺序表示点号、Northing、Easting、高程和编码；它不是 Surpac ASCII STR 的列序。先读取实际表头并记录映射，公开工具始终使用命名的 `x=East`、`y=North`、`z=Elevation`。

## 选择计算路线

已安装菜单可以通过 `surpac_function_catalog` 或 `surpac_app_catalog` 发现。现代脚本中的原生应用使用 `surpac_app_call`，按该脚本的 SHA、应用名和声明字段提交数据，不执行整份厂商 Tcl 脚本。

Surpac2020 的 `SURVEY NETWORK ADJUSTMENT` 在这条调用路线上接受 `ddd.mmss` 角度，例如 90°00′02″ 写作 `90.0002`。保存的 SNA 文件以弧度存储角度，不能把这个输出约定套回输入。标准差、长度、仪器高和对中误差分别按原生字段规定处理。

本机合成闭合网的原生计算在第二轮出现接近整周的角度残差，随后发散。零对中误差及其他角度对照也失败，未写回测站。失败报告保留；没有修改 Surpac 程序或许可。

`surpac_prepare_survey_adjustment` 提供独立的 **GNU Gama 2.31 / SVD** 路线。它与原生模型操作组合使用，计算方法在结果中明确标记。它不会把外部计算描述为 Surpac 原生求解，也不会因计算收敛就给出现场测量合格结论。

## 可选 GNU Gama 程序

该程序不随插件分发，也不是运行其他 Surpac 功能的前提。需要这条路线时，从 [GNU 官方 Windows 下载目录](https://ftp.gnu.org/gnu/gama/windows/)取得 `qgama-2.08.zip`，完整保留自己的下载副本，并选出其中的 `gama-local.exe`。当前已验证的程序实际报告版本为 2.31，其 SHA-256 为：

```text
b1da1574d825765c1bfbb52e49b71fb22a0d9d6f51c9f5df21fa8e8fbe86e3f3
```

把该文件的绝对路径作为 `gama_executable` 传入，无需修改 PATH 或全局配置。插件核对文件、版本及指纹，以无窗口子进程运行固定参数。其他构建应先做兼容验收，不通过重命名或绕过指纹检查接入。

GNU Gama 是独立的 GPL 程序，官方源码与许可见 [GNU Gama](https://www.gnu.org/software/gama/) 和 [2.31 源码](https://ftp.gnu.org/gnu/gama/gama-2.31.tar.gz)。插件只生成公开格式的 XML 并读取输出，不复制或链接其求解器代码。

## 数据契约

`network` 包含以下四项：

| 字段 | 内容 |
| --- | --- |
| `coordinate_convention` | 明确指定 `LOCAL_METRE_EN_Z_UP`；不自动换 CRS 或英尺/米 |
| `standard_deviation_evidence` | 总标准差的真实来源、已包含的误差项；合成测试应明确标记为人为给定 |
| `stations` | 每点的 `id,x,y,z,code,fixed_xy`；缺编码传 `null`，Z 保留原值 |
| `observations` | 水平距离、绝对方位角或水平角及其总标准差 |

水平距离使用 `kind="horizontal_distance"`、`from,to,value_m,sd_m`。方位角使用 `kind="azimuth"`、`from,to,value_degrees,sd_arcseconds`，从北顺时针。水平角使用 `kind="horizontal_angle"`、`at,backsight,foresight,value_degrees,sd_arcseconds`，从后视顺时针到前视。角度是十进制度，不是 `ddd.mmss`。

标准差必须为有依据的总标准差；插件不补造仪器精度、不把未知对中误差默认为零、不暗自换权。当前适配器处理具有两个不同固定 XY 测站、有冗余观测的连通二维网。斜距应先按真实仪器高和高差归算成水平距离；三维高程平差、相关观测的协方差不属于这个适配器。

内部转换明确为 Gama `X=North,Y=East`；距离为米，距离标准差为毫米；角度为 gon，角标准差为 cc。1 gon=0.9°，1 cc=0.324″。采用一致的输入和输出角单位，避免混合报告显示约定。

## 交付与继续操作

计算回执包含原始请求、XML、文字报告、调整坐标 CSV、结果 JSON，以及按明确编码分组的 STR。缺编码仍为空；文件分组编号只是管理标识。二维计算不改变 Z。秩亏、遗漏观测、未知点号、固定点变化或不完整输出会阻止结果通过。

接下来由 Agent 组合现有工具：

1. 将回执中的 STR 用 `surpac_load_artifact` 导入不同原生图层，按 D1 点号、D2 编码及命名 XYZ 核对。
2. 使用每层新鲜 digest 调用 `surpac_save_copy`，从保存文件实际重开；按返回的持久化坐标和舍入误差交付。
3. 如需回写测量数据库，先成对复制 SDB/ACCDB，再用官方 `SclQueryUpdate`、明确排序、逐点身份断言、`SclSetValueByName`、`SclUpdateRow` 更新副本。关闭数据库后重开，另用独立读取器核对。

本机2020中，`SclUpdateRow` 实际成功时返回空串，与手册所述的 `$SCL_TRUE` 不同。不要为该调用猜测 `expect=1`。若期望断言在调用后失败，该行可能已经提交；先读回，只补未完成的行，不重放整段程序。原生约束表达式与 SQL 也不应混用；本机验收使用排序后的逐行身份检查完成回写。

四测站合成验收中，固定点 A/B 和全部 Z、元数据、空值保留。Surpac 关闭重开后的坐标与独立 Access 读取一致，数据库坐标相对计算结果误差为零。STR 保存为三位小数后最大误差约 0.389 mm，未称为无损。所选合成权重的方差因子检查未通过，回执保留该结果，不替代 QAQC。
