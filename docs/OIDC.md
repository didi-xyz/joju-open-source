# Google and Microsoft sign-in

Both providers are optional. Joju shows a provider on `/login` when its client ID, client secret and a supported `PUBLIC_URL` are configured. These credentials enable sign-in only. They grant no access to a user's mailbox, contacts or files.

## Before you start

Complete the [installation checks](SELF_HOSTING.md#build-review-and-launch), including delivery of an account verification code. Joju still needs SMTP for account linking and some registrations.

Create a separate web client for each provider and environment. In the callbacks below, replace `https://billing.example.org` with the exact HTTPS origin set in `PUBLIC_URL`. Register the full callback without a trailing slash. Always start sign-in from the same origin.

| Provider | Web callback | Server settings |
| --- | --- | --- |
| Google | `https://billing.example.org/auth/google/callback` | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Microsoft | `https://billing.example.org/auth/microsoft/callback` | `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET` |

Joju uses the authorization code flow with PKCE and requests `openid email profile`. Keep secrets on the server. Use the same `SECRET_KEY` on all workers. Exclude callback query strings from proxy logs and support reports.

## Register a provider

**Google.** In your [Google Auth Platform](https://console.cloud.google.com/auth/overview) project, configure the audience, branding, authorized domain and test users. Create a **Web application** client. Add the Google callback under **Authorized redirect URIs** and save its ID and secret in the server settings. See [Google’s OpenID Connect setup](https://developers.google.com/identity/openid-connect/openid-connect).

**Microsoft.** In [Microsoft Entra](https://entra.microsoft.com/), open **App registrations** and [register a web client](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) for organizational and personal Microsoft accounts. Joju uses the `common` endpoint. Add the Microsoft callback as a **Web** redirect and keep implicit grants disabled. Use the **Application (client) ID** and the **Value** of a new client secret. Record its expiry and rotate it in advance. Joju supports client secrets only. If your deployment requires certificate or federated credentials, leave Microsoft sign-in off. See [Microsoft’s credential guidance](https://learn.microsoft.com/en-us/entra/identity-platform/how-to-add-credentials).

## Test sign-in

After editing `.env`, run `docker compose up -d --force-recreate web` to apply the new settings. A [container restart](https://docs.docker.com/reference/cli/docker/compose/restart/) alone keeps the old environment. Start from `/login` in a fresh browser, complete registration with a test account, sign out and sign back in. Confirm the workspace and check that canceling consent returns to sign-in.

- **New account.** Joju accepts a verified Google Gmail or Workspace address directly. Other Google addresses and Microsoft accounts require a code sent to the chosen mailbox.
- **Existing email address.** Linking requires a code sent to the verified Joju address. Unverified accounts must verify through their original sign-in first. A new identity cannot replace an existing link to the same provider.
- **Returning user.** Joju identifies the account by provider, issuer and subject. Changing the provider email leaves the Joju email unchanged. Users without workspace membership return to `/account`.

If sign-in fails, check the callback, browser origin, credentials and expiry. Start over after ten minutes. Before disabling a provider or changing its client ID, arrange another way for affected users to sign in. To hide a provider, clear both credentials and recreate the web container.

For development, register a separate localhost callback matching the actual port, for example `http://localhost:8000/auth/google/callback` for Compose with `PUBLIC_URL=http://localhost:8000`. In the [development environment](DEVELOPMENT.md), run `python -m pytest tests/test_oidc.py` to check the flow with simulated providers.
