# Surpac Agent

Connect GEOVIA Surpac 2020 to a local MCP-capable agent. Describe the task in chat; the agent can consult the installed manual, operate a working copy, and return native files with checks.

[Download](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.4.10-private.2) · [Chinese guide](USER_GUIDE.md) · [Development](docs/DEVELOPMENT.md) · [中文](README.md)

The current engineering release is 0.4.10. See [validation](docs/VALIDATION.md) for its scope and native execution evidence.

## Features

- Inspect drillhole tables and report field, depth, survey, and interval problems.
- Read and edit strings and points, then save and reopen the actual native file.
- Discover installed help, native commands, parameters, and interactive forms for agent-composed tasks.
- Build or update supported deposit models, compare estimates, and produce native sections and provenance tables.

Routine native and semantic-form operations do not use the host mouse. A separate Windows environment is optional for operations requiring physical GUI input.

## Install

You need Windows x64, a working Surpac 2020 installation with the relevant modules, and a local stdio MCP client. Download and extract `SurpacAgent-0.4.10-Windows-x64.zip` from [Releases](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.4.10-private.2). From the extracted folder, choose a new target directory and replace the example Surpac path:

```powershell
.\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'D:\Surpac\x64\bin\surpac2.exe'
```

The target contains generated configuration snippets for Codex, DSH, and other MCP clients. Merge the relevant entry into the client's configuration and reload it. Ask the agent to check the version and execution route; this installer reports **0.4.10**, build `0.4.10-local-candidate.1`, and **93 tools**. Existing chats may still use an older process; check the actual response. The bundle includes a private Python runtime, but not Surpac, its licence, or mine datasets.

Try asking: “Open this string file as a new working copy, produce a three-decimal summary, save it, and verify the saved file by reopening it.”

## Scope

Earlier engineering releases were exercised in the original Codex and DSH desktop chats, including saved-file verification, native solids, volume reports, and section delivery. The new 0.4.10 editing tools were exercised through an independent Gemini MCP session. Other software versions and untested native operations need their own validation. The project does not infer missing geology, density, QAQC, or units. See [validation](docs/VALIDATION.md) and [development](docs/DEVELOPMENT.md).

This repository is private and does not currently specify an open-source licence. Third-party notices are in [NOTICE.md](NOTICE.md). Surpac is a product of Dassault Systèmes GEOVIA; this is an independent integration.
