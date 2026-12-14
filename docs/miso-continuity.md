# Miso Continuity

See [Alpha 3 Phase 2](miso-alpha3-phase2.md) for the personal OAuth prototype, candidate extraction and security updates. The open-source release decision remains pending.

## Audit and implementation plan

- `Ai.phone_model` selects phone/local, Gemini, OpenAI API key, OpenRouter, or Groq. The SBP runtime bridges to it and has a separate bounded OpenRouter tool route. Keep those routes intact. Sign in with ChatGPT needs a dedicated local interactive client because the existing provider can receive requests from other users and agents.
- `Ai.miso_memory` already owns account profiles, linked Discord DMs and cross-client recall. The embedded Minecraft route binds a world and player to a profile. Keep imported transcripts in a separate local archive. Reuse profile-scoped recall for user-authored project notes.
- Keep persona defaults in a model-independent module. Preserve profile overrides and existing client permission checks.
- Verify archive operations, consent and FTS index consistency with synthetic exports. Run the Python suite against the reconstructed Phase 2 checkout and use the remote Phase 2 branch as the draft PR base.

## OpenAI authentication

[Open-source registration](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) uses dynamic registration, a stable host UUID, an issued per-account client ID, a loopback callback, OAuth state, OIDC nonce and S256 PKCE. Identity scopes are `openid profile email`. The plan flow requests `offline_access resource.invoke chatgpt.tokens.use.direct` for `https://api.openai.com/v1`. Verify the issued ID token and granted scopes before inference.

[Plan inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) uses the account's model catalog and streaming Responses API with storage disabled. Eligible plans include Plus and Pro for the documented open-source flow. The user's plan and workspace limits apply.

[Terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) require user-controlled runtime and user-authorized requests, prohibit using one person's subscription for another, and restrict the integration to the connected application. Keep plan credentials out of shared server routes, Discord, SDK endpoints, and background agents. Sign-in provides no conversation archive access.

### Eligibility and release status

The audited public repository tree has no project license, and its package metadata declares none. Public source alone does not establish the requested open-source release eligibility. [OpenAI also documents locally run personal projects](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt), which is a possible route for a personal ICARUS build. This PR leaves OAuth unimplemented pending the requested open-source eligibility verification. There was no account registration, authentication or inference. The [Terms of Use](https://openai.com/policies/row-terms-of-use/) also require parent or guardian permission for users under 18 and prohibit sharing credentials or bypassing usage limits.

For a future personal client, show the selected account and plan permission, discover models via `GET https://api.openai.com/v1/models`, and honor the account's usage limits and any 429 responses. See the [token reference](https://developers.openai.com/siwc/token-sharing-open-source/token-reference) for lifetimes. Keep it outside the shared provider registry and use macOS Keychain for tokens, isolated by issued registration and verified subject. [The session contract](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions) documents one-hour access tokens and rotating 30-day refresh tokens, with serialized refresh near expiry, replacing rotating credentials together, and revoking the refresh token at the issuer's advertised endpoint before clearing it on logout. If revocation cannot be confirmed, clear the local session and surface the ChatGPT Settings disconnect option. Review the privacy notice and app consent flow before release.

## Setup on ICARUS

From the branch checkout, run `python3 -m pip install -e .` in your existing Super-Bot virtual environment. The archive module also runs directly from the checkout with `python3 -m Ai.portable_memory` and only requires standard Python with SQLite FTS5. These commands work from fish.

1. Request an [official ChatGPT export](https://help.openai.com/en/articles/7260999-exporting-your-chatgpt-history-and-data), unzip it locally and read the conversations you intend to import.
2. Preview conversation IDs and titles with `super-bot-memory preview ~/Downloads/conversations.json`.
3. Import only reviewed IDs with `super-bot-memory import ~/Downloads/conversations.json CONVERSATION_ID --approve-sensitive`. Repeat for numbered JSON parts or newer exports. Every selected conversation is treated as potentially sensitive. Review its alternate branches before approving.
4. Search with `super-bot-memory search --user-only "ICARUS RAM"`. This surfaces candidate statements from your own messages. Inspect a result with `super-bot-memory show 17`. Replace its text using `super-bot-memory edit 17 < ~/Documents/replacement.txt`. Remove it from the archive using `super-bot-memory delete 17`.
5. Export a portable JSON snapshot using `super-bot-memory export ~/Documents/miso-archive.json`. The destination must be new. Preserve the SQLite database if you need to migrate current edits, deduplication and deletions to another installation. Close the archive commands before copying it, and keep owner-only permissions. Use `--db PATH` before the subcommand to select an existing archive.

To use a finding across Miso conversations, write it as a brief factual note via `python3 -m Ai.miso_admin --db /path/to/client.db add-project-note USERNAME`. The command prompts for the Super-Bot account password and note. Use `list-project-notes`, `edit-project-note USERNAME NOTE_ID` or `delete-project-note USERNAME NOTE_ID` with the same database. The list command prints JSON lines and can be redirected to a private file. Existing persona, style and skills settings still control how Miso replies. Existing client databases do not need an archive migration.

## Architecture and privacy

- SQLite stores conversation IDs, parent links, the active node, available creation timestamps, roles and text. FTS5 indexes title and body, and database triggers track edits and deletions. Imports are atomic per JSON file. A repeated conversation/message ID preserves local edits and tombstones. An updated export may move the active branch pointer.
- The archive belongs to the OS user and defaults to `~/.super-bot/chatgpt-archive.sqlite3`. It has no network access or runtime prompt integration. Imported system messages, instructions and other text cannot reach model prompts or tool dispatch through the importer.
- Shared project notes are separately authored by the user. Existing profile authorization controls lookup. TUI account sessions, linked Discord DMs and the configured private Minecraft route can recall matching notes through existing memory hooks. Other SDK routes keep their existing scope. The existing prompt builder limits retrieval to four entries and labels excerpts as reference data. A configured remote inference provider may receive those excerpts.
- The archive and exports are local plaintext. File permissions protect against other OS accounts on Unix. Filesystem encryption, backups and access by processes running under the same OS user are separate concerns. Deletion removes the content from results and export, but older SQLite pages, backups and prior exports may retain copies. Tombstones retain identifiers to block reimport.
- The importer handles JSON files up to 64 MiB each. Attachments, binary media, and non-text metadata beyond the documented graph and timestamps are outside the archive format. The JSON snapshot is for review or transfer to other tools. Restore uses a copy of the SQLite database. There is no automatic fact extraction, credential storage, or account-backed inference in this PR.
