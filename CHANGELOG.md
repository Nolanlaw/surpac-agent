
## 0.4.10 — native view editing

- Address vertices in an object-bound native orthographic capture; retain overlapping depth candidates.
- Preview a point move or Segment translation from an image destination with explicit axis/plane constraints.
- Preserve locked coordinates, D1–D100 and closing vertices; use the existing native apply/save/reopen flow.
- Keep original files and layers and reject stale geometry or changed capture bytes.
- Report generic geometry tolerances in project units and expose native export rounding separately from exact coordinate preservation.
- Natural-language Gemini MCP composition and independent saved-file checks passed; 342 source tests passed.
- Native Surpac2020 point edit, export and actual saved-file reopen verified without physical input.

# 更新记录

## 0.4.9

- 可以把指定的 DTM 和同名 STR 一起复制到工作区，保留文件名及原件，并查询工作区文件的 SHA256；Agent 无需借助终端取得模型指纹。
- 原生重开 DTM 后，可按三维射线查询三角面，也可将正交视图截图中的位置转换为射线并查找交点。结果绑定实际截图和三角网快照，标明截断、并列交点以及原生 ID 的含义。
- 视图射线查询不修改 Surpac 的图形选择；图层遮挡、裁剪、之后的编辑及专业地质解释需要另行检查。
- 像素射线的距离以包围盒前的射线起点为基准；回执明确标识，避免误称为相机距离。
- 对同一笛卡尔坐标系的两个 XYZ 坐标提供确定性的三维距离计算；返回项目坐标单位，不猜测米制和坐标轴的地理方向。
- 测量报告直接由计算结果生成 Markdown、JSON 和回执，保存后实际读回。核验时用原始输入指纹重新计算，修改单位、距离或方位后，即使同时改写旁边的校验值也不能通过。

## 0.4.8-private.1

首次整理为私有 GitHub 交付：保留 0.4.8 原生 MCP 能力和独立安装包，移除历史课程适配器中与本机有关的固定来源路径。原始来源未知时保持未知，并单独记录项目内副本位置。

安装与打包过程对 Windows 临时目录共享冲突作短时重试；目标目录已被其他进程创建或错误持续时，保留错误并停止。

0.4.8 的原生剖面流程支持准备孔号、已有化验／岩性柱和区间来源表，生成 DWF、PNG 与 STR，再由新进程召回并核对。原生函数支持表格参数、重复表单和后续表单接续。
## 0.5.0 candidate — compose native operations

- Add `surpac_scl_call`: documented, source-bound object API programs with per-program refs, expected identities and partial error receipts.
- Drive native point edits, 3D point dragging, triangle selection/deletion and window operations using coordinate tables; keep the host cursor free.
- Search installed Tcl tutorial examples without executing them. Report malformed examples while keeping intact results usable.
- Stage local Access DDB/MDB copies with explicit source encoding and relocated copied headers.
- Extend native estimation to three-angle anisotropy and nested spherical structures. Record equal-distance informing ambiguity in independent validation.
- Add semantic standard Win32 modal controls and inventory native model/database/report outputs.
- Preserve existing sources, scientific unknowns and previous accepted evidence. The connected chat reports its own loaded build.
