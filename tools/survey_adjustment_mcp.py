"""Optional independent survey computation, composed with native Surpac tools."""
import asyncio
import hashlib
from pathlib import Path
import re

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, Field

from mesh_query_mcp import Identifier
from session_mcp_tools import mutation_reply
from surpac_bridge.survey_adjustment import adjust, validate_network


class SurveyAdjustmentInput(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True)
    session_id: Identifier
    command_id: Identifier
    gama_executable: str = Field(min_length=1,max_length=1024)
    network: dict = Field(description='coordinate_convention=LOCAL_METRE_EN_Z_UP; standard_deviation_evidence; stations=[{id,x,y,z,code,fixed_xy}]; observations of kind horizontal_distance with from/to/value_m/sd_m, azimuth with from/to/value_degrees/sd_arcseconds, or horizontal_angle with at/backsight/foresight/value_degrees/sd_arcseconds. All standard deviations must include the intended error model. Null point code means missing, not zero.')


def prepare(params,root,sessions):
    root = Path(root).resolve()
    validate_network(params.network)
    intent = dict(action='prepare_survey_adjustment',network=params.network,gama_executable=params.gama_executable)
    def work(directory):
        result = adjust(directory,params.network,params.gama_executable)
        files = {}
        for path in directory.iterdir():
            if path.is_file() and (path.name in {'network.xml','adjustment.txt','adjustment.xml',
                    'adjustment.json','adjusted_points.csv'} or re.fullmatch(r'points_[0-9]{3}\.str',path.name)):
                files[path.name] = dict(artifact=path.relative_to(root).as_posix(),
                    sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        return dict(adjustment=result,artifacts=files,originals_preserved=True,
            next_action='Stage the supplied code-group STR files in this owned Surpac copy, load them as separate layers, then save/reopen and verify every named XYZ. A copied survey database can be updated through documented SclUpdate/SclProcess and independently reopened. This calculation alone is not a native Surpac or field acceptance.')
    result = sessions.get(params.session_id)._command(params.command_id,intent,work)
    if result.get('state') == 'SUCCEEDED':
        for name,item in result['artifacts'].items():
            file = (root/item['artifact']).resolve()
            expected = root/'runs/surpac-session'/params.session_id/params.command_id/name
            if (file != expected.resolve() or not file.is_relative_to(root)
                    or hashlib.sha256(file.read_bytes()).hexdigest() != item['sha256']):
                raise ValueError('Survey output changed; reconcile the original command rather than replaying it')
    return result


def register(mcp,root,sessions):
    @mcp.tool(name='surpac_prepare_survey_adjustment',annotations=ToolAnnotations(
        readOnlyHint=False,destructiveHint=False,idempotentHint=False,openWorldHint=False))
    async def prepare_network(params:SurveyAdjustmentInput)->dict:
        """Adjust an explicit local metre 2D survey network with the optional pinned GNU Gama2.31 Windows executable, a separate GPL program not bundled with this plugin. Supply station/code identities, fixed XY, real source Z and total observation standard deviations with their evidence. Produces checked XML, report, CSV and code-group STR files; preserves missing codes and unadjusted Z. Composes with native staging, layer import, save and reopen, which must still be verified. Use when an independent method is requested or a native adjustment failed; do not hide which solver ran or invent weights. 3D height adjustment and correlated observations are outside this adapter."""
        return mutation_reply(await asyncio.to_thread(prepare,params,root,sessions))
