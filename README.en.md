# Surpac Agent

Connect GEOVIA Surpac 2020 to a local MCP-capable agent. Describe the task in chat; the agent can consult the installed manual, operate a working copy, and return native files with checks.

[Windows download](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.5.0-candidate.7-r1) · [Installation](USER_GUIDE.md) · [Native protocol](docs/NATIVE_OPERATIONS.md) · [中文](README.md)

The current source candidate is 0.5.0-candidate.7: documented SCL API composition, native coordinate picks/drags, copied local databases, rotated and block-varying anisotropy, nested-spherical estimation, roads and CAD roundtrips. See [validation](docs/VALIDATION.md) for actual execution and delivery status.

## Features

- Inspect native private-window PNGs and saved reports, including legacy Chinese text.
- Inspect drillhole tables and report field, depth, survey, and interval problems.
- Read and edit strings and points, then save and reopen the actual native file.
- Discover installed help, native commands, parameters, and interactive forms for agent-composed tasks.
- Compose new documented SCL object calls without a prewritten task macro; drive native point/triangle selection and dragging with coordinate tables.
- Invoke source-declared modern native applications, inspect and act on owned WPF module controls, and submit literal legacy record rows.
- Generate native drillhole logs and section/plan-strip plots; import checked surface envelopes and independently adjusted survey points.
- Build or update supported deposit models, compare estimates, and produce native sections and provenance tables.

Routine native and semantic-form operations do not use the host mouse. A separate Windows environment is optional for operations requiring physical GUI input.

## Install

You need Windows x64, a working Surpac 2020 installation with the relevant modules, and a local stdio MCP client. Download `SurpacAgent-0.5.0-candidate.7-r1-native-Windows-x64.zip` from [Releases](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.5.0-candidate.7-r1) and extract it. Access requires a GitHub account with permission to this private repository. The Code ZIP contains source only. From the extracted folder, choose a new target directory and replace the example Surpac path:

```powershell
.\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'D:\Surpac\x64\bin\surpac2.exe'
```

The target contains generated configuration snippets for Codex, DSH, and other MCP clients. Merge the relevant entry while preserving other services. The 0.5.0 candidate reports **0.5.0**, build `0.5.0-candidate.7`, and **110 tools**. Check the actual chat response after loading the connection. The bundle includes private Python, not Surpac, its licence, or mine datasets.

Windows Actions builds the native-interface ZIP from official CPython and 49 version/hash-pinned dependencies, then verifies a clean install, imports, archive contents and the real installed MCP catalog. It does not run Surpac. This download omits the optional physical-GUI provider; routine native, Java accessibility and WPF semantic tools do not require it.

Try asking: “Open this string file as a new working copy, produce a three-decimal summary, save it, and verify the saved file by reopening it.”

## Scope

Earlier engineering releases were exercised in the original Codex and DSH desktop chats, including saved-file verification, native solids, volume reports, and section delivery. A Gemini MCP session exercised the 0.5.0 candidate from an independent installation: it read the official SCL manual, composed object calls, saved and natively reopened the result. An independent file reader verified every D1–D100 field and the intended coordinates. Both original Codex and DSH desktop chats passed the candidate.3 generic SCL edit, save and native reopen task. The original DSH chat also completed the candidate.7 help-driven2m native pit-wall pushback, save/reopen and normal window close; the original Codex connection awaits its host reconnect. Their saved files match, and every XYZ value and D1–D100 field was independently verified. Other software versions and untested native operations need their own validation. The project does not infer missing geology, density, QAQC, or units. See [validation](docs/VALIDATION.md) and [development](docs/DEVELOPMENT.md).

This repository is private and does not currently specify an open-source licence. Third-party notices are in [NOTICE.md](NOTICE.md). Surpac is a product of Dassault Systèmes GEOVIA; this is an independent integration.
