# Surpac Agent

Connect GEOVIA Surpac 2020 to a local MCP-capable agent. Describe the task in chat; the agent can consult the installed manual, operate a working copy, and return native files with checks.

[Download](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.4.8-private.1) · [Chinese guide](USER_GUIDE.md) · [Development](docs/DEVELOPMENT.md) · [中文](README.md)

The current source is the 0.4.9 candidate; the linked GitHub installer remains the published 0.4.8 release. See [validation](docs/VALIDATION.md) for their respective scope.

## Features

- Inspect drillhole tables and report field, depth, survey, and interval problems.
- Read and edit strings and points, then save and reopen the actual native file.
- Discover installed help, native commands, parameters, and interactive forms for agent-composed tasks.
- Build or update supported deposit models, compare estimates, and produce native sections and provenance tables.

Routine native and semantic-form operations do not use the host mouse. A separate Windows environment is optional for operations requiring physical GUI input.

## Install

You need Windows x64, a working Surpac 2020 installation with the relevant modules, and a local stdio MCP client. Download and extract `SurpacAgent-0.4.8-private.1-Windows-x64.zip` from [Releases](https://github.com/Nolanlaw/surpac-agent/releases/tag/v0.4.8-private.1). From the extracted folder, choose a new target directory and replace the example Surpac path:

```powershell
.\Install.ps1 --target 'D:\SurpacAgent' --surpac-executable 'D:\Surpac\x64\bin\surpac2.exe'
```

The target contains generated configuration snippets for Codex, DSH, and other MCP clients. Merge the relevant entry into the client's configuration and reload it. Ask the agent to check the version and execution route; the published installer above reports **0.4.8**. A candidate build may report a different version. The bundle includes a private Python runtime, but not Surpac, its licence, or mine datasets.

Try asking: “Open this string file as a new working copy, produce a three-decimal summary, save it, and verify the saved file by reopening it.”

## Scope

The current engineering build has been exercised in the original Codex and DSH desktop chats, including saved-file verification, native solids, volume reports, and section delivery. Other software versions and untested native operations need their own validation. The project does not infer missing geology, density, QAQC, or units. See [validation](docs/VALIDATION.md) and [development](docs/DEVELOPMENT.md).

This repository is private and does not currently specify an open-source licence. Third-party notices are in [NOTICE.md](NOTICE.md). Surpac is a product of Dassault Systèmes GEOVIA; this is an independent integration.
