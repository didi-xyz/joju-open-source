# Connect ChatGPT to Joju over OAuth

The MCP endpoint is `/mcp` on your Joju installation. For example, a server with `PUBLIC_URL=https://billing.example.org` provides `https://billing.example.org/mcp`. Use the same trusted HTTPS origin throughout the connection, including discovery, consent and token exchange.

OAuth is **disabled by default**. A service operator must configure the exact callback from the ChatGPT connection before anyone can link it. This optional flow is separate from API key authentication and Google or Microsoft sign-in.

## Operator setup

1. Register the MCP service with the client using the [OpenAI authorization guide](https://developers.openai.com/plugins/build/auth). Select a predefined public client with client ID `joju-chatgpt`, token endpoint authentication method `none`, authorization code and PKCE S256. There is no client secret.
2. Copy the exact production redirect URI from that connection to the web service's `MCP_REDIRECT_URI` variable. The supported values are `https://chatgpt.com/connector_platform_oauth_redirect` or a specific callback at `https://chatgpt.com/connector/oauth/{callback_id}`. Replace the placeholder with the actual identifier. Only one exact URI can be active. Wildcards, query strings, fragments and different origins disable this feature. Check that your reverse proxy preserves the external host and HTTPS scheme so incoming requests match `PUBLIC_URL`.
3. Apply the database migration and deploy. On your own origin check discovery at `/.well-known/oauth-protected-resource/mcp` and `/.well-known/oauth-authorization-server`. Verify the issuer and endpoint URLs before signing in. An unconfigured service returns 404 and a plain bearer challenge. The setup implements a predefined client only. Clients requiring dynamic registration, refresh tokens or confidential-client authentication need a different integration.
4. Test in a separate workspace with sample records. Confirm an invoice-only connection cannot read expenses. Pause automations and verify the access token stops working, including after resuming. Removing the environment variable and redeploying disables OAuth. Rotate or revoke linked keys before restoring the same callback if all previous grants should remain invalid.

## Owner consent

Select the correct company and create an assistant key in **Settings → API keys**. Choose only the read permissions and proposed changes required. A dedicated key makes it easy to disconnect this client independently. The OAuth browser flow never asks for the key secret.

When ChatGPT opens Joju, sign in as the administrator who created the key, verify the company, the key name, permissions and limits, then approve or cancel. If prompted to sign in separately, return to the original tab and select **Continue**. ChatGPT can immediately retrieve permitted records. Proposed changes still require a separate decision in Joju. Access lasts up to one hour. Reconnect after expiration.

Rotate or revoke the selected key to invalidate the connection. Pausing automations removes this company's active grants and pending OAuth codes. It also blocks other API access until an administrator resumes it. Disconnecting a client does not undo previously approved actions.

## Protocol and retention

* The issuer is the exact `PUBLIC_URL` without a trailing slash. The resource is that origin followed by `/mcp`. The scope is `joju:assistant`. The key's individual permissions and limits constrain the available data and actions.
* Request `GET /oauth/authorize` with `response_type=code`, `client_id`, `redirect_uri`, `resource`, `scope`, a unique `state`, `code_challenge` and `code_challenge_method=S256`. Consent pages expire after ten minutes. The callback includes the issuer and state, plus a single-use code or an access denial.
* Exchange within two minutes via form-encoded `POST /oauth/token` with `grant_type=authorization_code`, `client_id`, `redirect_uri`, `resource`, `code` and `code_verifier`. Replay of a successful exchange with the correct verifier invalidates the earlier token. Restart authorization after a lost token response.
* Use the bearer token only on `POST /mcp`. Token and code values are stored as hashes. Expired grants are purged by the maintenance task. Keep authorization parameters, callback locations, codes, verifiers and tokens out of analytics and request logs.
* See [Model Context Protocol authorization](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization) for resource discovery and the [ChatGPT authorization contract](https://developers.openai.com/plugins/build/auth) for redirect handling.
