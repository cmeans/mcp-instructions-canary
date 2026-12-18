# mcp-instructions-canary

How much of an MCP server's `instructions` reaches the model? Clients differ: some pass all of it, some cut it short without saying so, and some drop it. The only way to know is to ask the model what it can see.

It was built to fill one row of [canimcp](https://canimcp.dev), the caniuse-style matrix of which MCP features each client supports: `instructions.delivered`, "Server instructions reach the model" (proposed in [blues/canimcp#37](https://github.com/blues/canimcp/issues/37), added in [#40](https://github.com/blues/canimcp/pull/40)). Server authors can't learn this from the spec, which sets no limit, so each client's cut has to be measured. Measure a client here, then send the result to canimcp ([below](#send-the-result-to-canimcp)).

This is a tiny MCP server built for that question. Its instructions (33,000 characters) and one tool's description (10,240 characters) hold made-up marker words at known character positions, with filler between them. You ask the model to list the words it can see, and `grade` turns its answer into the length the client delivered.

- **Fresh words for every run.** Each run makes up new words, so no model can know them in advance and a guess can't match. The answer key stays on your machine, in a folder the server never sends to the client. A client with its own file tools could still read it, so keep them out of the test (below).
- **The cut, pinned.** Words sit 24 characters apart around the limits seen in practice (1,024, 2,048, 4,096, 8,192, 16,384, 32,768), so a cut there is pinned to a 24-character window, and to within 4,744 characters anywhere else. The last word ends the text, so `yes` means all of it arrived.
- **The handshake, logged.** The server records each request's method, protocol version and client name and version, so a result says which protocol revision it was measured on.
- **One file.** `canary.py` needs Python 3.11+ and, to serve, the MCP Python SDK; `uv` installs it on the fly. No account, network service or real data is involved.

## Run it

You need [uv](https://docs.astral.sh/uv/).

```sh
git clone https://github.com/cmeans/mcp-instructions-canary
cd mcp-instructions-canary
uv run canary.py new        # start a run: fresh words, new answer key
```

1. **Add the server to your client** (below), named `canary`, then start or restart the client so it loads this run's words. A new run always needs a restart.
2. **Start a new conversation** and give the model the prompt that `uv run canary.py prompt` prints. Don't add anything to it.
3. **Grade the answer:** copy the model's whole reply into a file and run `uv run canary.py grade answer.txt` (or pipe it in). Each graded answer is kept in the run's folder (`runs/<run id>` in the state folder) as `answer-1.txt`, `answer-2.txt` and so on.

Run `new` again for each test: a model that has seen one run's words in a conversation could repeat them.

### Adding the server

The command is the same everywhere: `uv run /full/path/to/canary.py serve`. Use the full path, since a client may start the server from any folder.

**Claude Code:** for a clean measurement, run it with only this server and with no built-in tools, so nothing can read the answer key:

```sh
claude --strict-mcp-config --mcp-config '{"mcpServers": {"canary": {"command": "uv", "args": ["run", "/full/path/to/canary.py", "serve"]}}}' \
  --tools ""
```

`--tools ""` turns off every built-in tool and keeps the canary's own. It also turns off tool search, so Claude Code loads the canary's tool descriptions up front and the tool description gets measured too.

Any client that can read local files can find the key in `~/.mcp-instructions-canary`. Where you can't turn its file tools off, point `MCP_CANARY_STATE` at a folder those tools aren't allowed into (the server itself still reads and writes it), for `new`, `serve` and `grade` alike. Set it in your shell for `new` and `grade`, and in the server's entry for `serve`, since a client that starts the server may not pass your shell's variables on:

```json
"canary": {
  "command": "uv",
  "args": ["run", "/full/path/to/canary.py", "serve"],
  "env": {"MCP_CANARY_STATE": "/full/path/to/canary-state"}
}
```

**Clients with an `mcpServers` JSON config** (Claude Desktop, Cursor, Windsurf and many others):

```json
{
  "mcpServers": {
    "canary": {
      "command": "uv",
      "args": ["run", "/full/path/to/canary.py", "serve"]
    }
  }
}
```

**Remote (HTTP) clients:** `uv run canary.py serve --http 127.0.0.1:8000` serves Streamable HTTP at `/mcp`. A hosted client needs a public HTTPS URL in front of it, such as a tunnel; that setup is yours.

## Reading the result

```
Handshake (from the server's log):
  server/discover  protocol 2026-07-28  client claude-code 2.1.349  (2x)
  tools/list  protocol 2026-07-28  client claude-code 2.1.349  (1x)

Control word: not seen. ...
Instructions: cut after at least 4,096 and fewer than 4,120 characters (of 33,000).
Tool description: not seen. ...

canimcp instructions.delivered: partial
  notes: keeps the first 4,096 to 4,119 characters
```

- **Instructions** gives the window the cut falls in, `every marker word reached the model` (nothing cut, up to 33,000 characters), or `no marker word reached the model` (so fewer than 150 characters, if any).
- **Control word** is a word in a short tool description. Seen, it shows the model sees this server, so no instructions words means the client didn't deliver them (`no`). Not seen proves nothing: some clients load a tool's description only when the model asks for it (Claude Code does, unless it runs with `--tools ""` as above). For such a client, ask in a new conversation for the model to load the canary's tools through its tool search, without calling them, and then list the words; grade that reply. The Claude Desktop row below was measured with this prompt, in full: *This is a test of what an MCP client shows you. Use only your tool-loading mechanism (the search or load step that turns a deferred tool's name into its full definition) to load the definitions of the two tools from the server named "canary": canary_control and canary_description. Don't call either canary tool, and don't call any other tool. Once they're loaded, look at everything you now have about the "canary" server: its server instructions, if any, and both tools' descriptions. List every marker word you can find there (each follows the words "Marker word:"), exactly as written, one per line, in the order they appear, and say where you found each (instructions, or the name of the tool). Don't guess or make up words. Then answer two questions: 1. Did any server instructions for "canary" appear, either before or after you loaded the tools? If so, where did they appear? 2. Did loading the tools change anything else you can see about that server? Then stop.*
- **Tool description** reads the long tool's description the same way. "Not seen" can mean the client loads descriptions on demand rather than cuts them.
- **Words seen after a missing one** means the model skipped a word, not that the client cut there: ask again, or start a new run.
- **No traffic logged** means this run's server logged nothing: the client didn't start it (check the path and restart the client), it uses another state folder (`MCP_CANARY_STATE`), or it couldn't write the log. The server's stderr tells them apart (in the client's MCP log, if it keeps one, or your terminal with `--http`): it starts with a line naming the run it serves and its state folder, and says so if it can't write the log.

The last line is the status for canimcp's `instructions.delivered` row: `yes`, `partial` with the limit, `no`, or `unknown`.

## Send the result to canimcp

[canimcp.dev](https://canimcp.dev) is where server authors look this up, so a result belongs there. File a [client support report](https://github.com/blues/canimcp/issues/new?template=client-support-report.yml); a bot turns it into a pull request for canimcp's maintainers to review.

Open an issue in this repo first, with the client and its version, the platform, the `grade` output and the model's answer: the report needs a public source, and the issue can be it. Then fill in the form:

- **Client ID:** the canimcp client in [`data/clients/`](https://github.com/blues/canimcp/tree/main/data/clients) whose `clientInfo_name` matches the client name on `grade`'s handshake line (for example `claude-code`), so the cell lands on the right row.
- **Client name** and **Client URL:** as in that client's file (an existing client keeps its own).
- **Feature IDs:** `instructions.delivered`.
- **Support status:** the `canimcp` line at the end of `grade`'s output.
- **Notes:** `grade`'s `notes:` line when there is one, plus:
  - the protocol revision from the handshake line, and how many servers the client had configured;
  - for `yes`, the length tested (33,000 characters);
  - the surface you tested (app, chat or agent mode, local or remote server), since one client id can cover several and they may differ. canimcp asks for this especially with `no`.
- **Source URL:** the issue.
- **Version tested:** the version a user sees (the app's own version, when it differs from the handshake's).

With `unknown`, there's nothing to report yet: find out why first (see the bullets above).

## Results so far

Runs made with this canary. [canimcp.dev](https://canimcp.dev) has the current matrix.

| Client | Version | Protocol | Instructions delivered | Tool description delivered | Source |
|---|---|---|---|---|---|
| Claude Code | 2.1.349 | 2026-07-28 (`server/discover`) | first 4,096 characters, then `… [truncated]` | not measured | [cmeans/mcp-synology#965](https://github.com/cmeans/mcp-synology/issues/965) |
| Claude Code | 2.1.352 | 2026-07-28 (`server/discover`) | first 4,096 to 4,119 characters | first 4,096 to 4,119 characters (with `--tools ""`) | [#11](https://github.com/cmeans/mcp-instructions-canary/issues/11) |
| Claude Desktop, chat (Linux) | 19.28495.1 (handshake: `claude-ai 0.1.0`) | 2025-11-25 (`initialize`) | none, before or after the model loaded the canary's tools. None of the 18 local servers' instructions reached it up front (17 in `claude_desktop_config.json` plus one installed extension; among them clipboard, Context7 and six mcp-synology servers, which send instructions), while the model did see instructions from servers the app connects itself | all 10,240 characters, once the model loads the tool (until then it sees tool names only) | [#10](https://github.com/cmeans/mcp-instructions-canary/issues/10) |
| Cursor, agent chat (Linux) | 3.35.11 (handshake: `cursor-vscode 1.0.0`) | 2025-11-25 (`initialize`) | first 20,000 to 23,999 characters, then a notice telling the model to call `GetDynamicTools` for the full text; all 33,000 characters once it does (Cursor saved the result to a file, which the model then read) | all 10,240 characters, once the model loads the tool (until then it sees tool names only) | [#25](https://github.com/cmeans/mcp-instructions-canary/issues/25) |

Measured another client? Open an issue here and [send it to canimcp](#send-the-result-to-canimcp), and it can join this table.

## Limits

- It measures what the model reports seeing. A model can miss a word in 33,000 characters of filler; the grader catches a gap, but not a model that misses every word after some point. Asking twice on a fresh run settles it.
- Characters are ASCII, so a limit in bytes, UTF-16 units or characters reads the same. A limit in tokens shows up as a character count for this text only.
- Clients that leave the instructions to the model's discretion, or summarize them, aren't covered: the test checks for verbatim words.

## License

Apache-2.0
