# Miso Alpha 3 Phase 2

## Security review

- TUI private-memory excerpts previously shared the system message with configuration. They now enter as reference data in a user-role message preceding the current request. Account-bound sessions reject peer login, and memory still requires the matching authenticated account. Private chat event delivery rechecks account authorization so a socket with a revoked login cannot receive later replies.
- Generic SBP tasks and non-Miso private chats previously had a path to the private persona loader through the agent name. The configured persona now loads only in the designated Miso Minecraft route after authorization. The route binds the adapter principal as well as the world, player and agent IDs. Keep that credential private. A process holding the authorized adapter secret can still impersonate the player at this trust boundary.
- Linked Discord memory uses the existing DM and sender-identity checks. The tests drive TUI, Discord and Minecraft with a synthetic raw archive and a separate reviewed note, and check model inputs and rejected ownership claims.
- Archive SQL binds the conversation and message IDs, review IDs and search expression as parameters. Search builds FTS expressions from quoted tokens. Archive deletions retain an ID tombstone, and source deletion clears derived candidates in the same transaction. Old SQLite pages, exports and backups may retain data.
- Raw imports and extracted candidates have no code path into inference, system instructions, permissions or tools. Reviewed project notes still go through the existing bounded retrieval path and can be sent to the selected inference provider. Prompt role separation reduces instruction priority, but a model can still be influenced by reference text.

### Minecraft configuration

With private Miso Minecraft already configured, select the adapter credential with the following fish command, then restart the host from that environment. A sole eligible adapter is selected automatically. When multiple adapters have the relevant environment and model grants, an explicit choice is required. The route still relies on the adapter to verify player identity in the game.

```fish
set -gx SUPER_BOT_SBP_MISO_MINECRAFT_PRINCIPAL owner-adapter
```

## Candidate review workflow

Use the [archive setup and approval instructions](miso-continuity.md) with a synthetic archive first. Extraction is offline, opt-in and incremental. Each batch reads up to 250 user-role messages and up to 8,192 characters per message. It looks for explicit English statements about projects, hardware or software preferences, architectural choices and reply style. Candidates carry source IDs and timestamps. Duplicate detection matches text within a subject. Conflict and outdated flags compare differing text and available dates for that subject. These flags require human judgment, and can miss paraphrases or mark compatible statements.

```fish
super-bot-memory extract --batch 100
super-bot-memory candidates --after 0
super-bot-memory candidate-edit 7 < /path/to/reviewed-note.txt
super-bot-memory candidate-accept 7
super-bot-memory candidate-reject 8
```

Review lists up to 50 records after the supplied candidate ID. Acceptance keeps the candidate in the archive and includes it in the JSON export. To share a reviewed fact across Miso clients, use the existing `miso_admin add-project-note` flow and deliberately enter the fact. After sharing, manage that separate note with `edit-project-note` or `delete-project-note`. Editing or deleting its archive source invalidates derived archive candidates. It cannot remove a separately authored note or prior model replies.

## Personal ChatGPT sign-in on ICARUS

OpenAI explicitly documents plan usage for locally run personal projects. The new macOS terminal client is limited to this use. The public project still needs an explicit licensing decision before distributing this as an open-source integration. OpenAI's rules require owner-controlled operation and separate permission for plan usage. Read the [official cookbook](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt), [SIWC terms](https://openai.com/policies/sign-in-with-chatgpt-terms/) and [Terms of Use](https://openai.com/policies/row-terms-of-use/). Users under 18 require permission from a parent or legal guardian under the Terms of Use.

The client uses a loopback callback with state, nonce and S256 PKCE, validates ID-token signature, issuer, audience and subject, and checks the granted plan scopes. It opens the system browser for consent. The macOS Keychain holds the renewable session and stable registration for one local ChatGPT identity. An OS file lock serializes potentially rotating refreshes and logout. Revocation uses issuer discovery, with bounded retries and local cleanup if remote confirmation is unavailable. It discovers models and sends prompts through streaming `POST /v1/responses` with `store: false`. Rate or plan limits surface to the user without routing around them. The client is separate from the server, SDKs, Discord, agent tools and the archive. Requests consume the selected account's eligible plan allowance and may be subject to provider limits. See [registration](https://developers.openai.com/siwc/token-sharing-open-source/sign-in), [sessions](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions) and [inference](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference).

```fish
python3 -m pip install -e '.[chatgpt-personal]'
super-bot-chatgpt-personal login
super-bot-chatgpt-personal models
super-bot-chatgpt-personal chat MODEL_SLUG
super-bot-chatgpt-personal logout
```

### Manual smoke test after account approval

1. Confirm the Keychain is unlocked. Start login from a private terminal, cancel the first browser attempt, and verify the app reports an incomplete or declined connection.
2. Start login again, check the app name and workspace on OpenAI's consent screen, then grant eligible plan access. Verify the models command lists the signed-in account's catalog.
3. Ask a model for a short synthetic reply. Verify it completes and check ChatGPT Settings for app usage. Confirm you can still use the existing provider through ordinary Super-Bot.
4. After access-token expiry, run the models command again and check that the registration remains usable. Sign out and verify the models command asks you to sign in. Use ChatGPT Settings to disconnect if remote revocation could not be confirmed.
5. With a synthetic archive, generate and edit a candidate, accept it and inspect the JSON export. Delete the source and reimport the same export. Confirm neither the deleted message nor its candidate comes back.

OAuth network behavior is tested with synthetic credentials and mocked HTTP. Real browser consent, live Keychain behavior, plan inference and account-specific eligibility remain unverified. The CLI supports one registration, a single prompt per invocation and no archive access. Actual permissions and allowances are determined by OpenAI. This branch makes no live account requests.

## Licensing recommendation

| License | Reuse terms | Patent and source obligations |
| --- | --- | --- |
| MIT | Permissive. Preserve the copyright and license notice. | No explicit patent grant in the text. Distributors may keep modifications closed. |
| Apache 2.0 | Permissive. Preserve required notices and mark modified files. | Express contributor patent grant and patent litigation termination. Distributors may keep modifications closed. |
| GPLv3 | Reciprocal when distributing covered works. | Convey corresponding source under GPLv3 and observe its patent provisions. Running the service for others over a network alone does not trigger the distribution requirement. |

Recommend **Apache 2.0** for broad SDK and integration adoption with an express contributor patent grant. MIT is simpler if minimal notice obligations matter most. GPLv3 fits a goal of keeping distributed derivatives open. Verify rights to existing code, third-party components, assets and SDKs before applying any project license. No license was added. [MIT](https://opensource.org/license/mit) · [Apache 2.0](https://www.apache.org/licenses/LICENSE-2.0) · [GPLv3](https://www.gnu.org/licenses/gpl-3.0.en.html)
