# Google and Microsoft sign-in

Each provider is optional. Joju shows its sign-in button when `PUBLIC_URL` and both of that provider’s credentials are configured. Register separate clients for development and production. Keep secrets in the server environment and out of source control, chat and logs.

## Before enabling a provider

1. Apply the database migrations and confirm that the app can send a verification code through its configured SMTP service.
2. Set `PUBLIC_URL` to the exact HTTPS origin of your installation. Replace `https://billing.example.org` below with this origin. Register the matching callback, including its path and without a trailing slash. Sign in from this same origin.
3. Keep the same high-entropy `SECRET_KEY` across workers. Check that proxies preserve HTTPS and that access logs exclude callback query strings, which may contain short-lived authorization codes.

| Provider | Web callback | Server variables |
| --- | --- | --- |
| Google | `https://billing.example.org/auth/google/callback` | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` |
| Microsoft | `https://billing.example.org/auth/microsoft/callback` | `MICROSOFT_CLIENT_ID`, `MICROSOFT_CLIENT_SECRET` |

These are server-side web clients. Joju requests only `openid email profile` and uses the authorization code flow with PKCE. It does not require mailbox, contacts, file or offline permissions.

## Google

1. Open [Google Auth Platform](https://console.cloud.google.com/auth/overview) in the Joju project. Configure the branding, authorized domain, support address and audience. Use an external audience for public sign-in. Add test users while in testing mode.
2. Under **Clients**, create a **Web application** and add the Google callback above to **Authorized redirect URIs**. Copy its ID and secret into the web service’s environment.
3. Test with a designated user. Follow [Google’s setup guide](https://developers.google.com/identity/oauth2/web/guides/get-google-api-clientid) for consent and publishing before opening sign-in to customers.

## Microsoft

1. In the [Microsoft Entra admin center](https://entra.microsoft.com/), choose **Entra ID → App registrations → New registration**. Select the audience that includes all Entra tenants and personal Microsoft accounts. Set the redirect platform to **Web** and enter the Microsoft callback above.
2. Use **Application (client) ID** for `MICROSOFT_CLIENT_ID`. Under **Certificates & secrets**, create a client secret and save its **Value** in `MICROSOFT_CLIENT_SECRET`. Record the expiry date for rotation. Keep implicit grants disabled.
3. Check the app’s branding and publisher details. Test with a personal account and an organizational account whose administrator permits the app. See Microsoft’s [app registration](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) and [credential setup](https://learn.microsoft.com/en-us/entra/identity-platform/how-to-add-credentials) guides.

## Verify the rollout

Restart the web service after saving the credentials. On `/login`, use a designated test account in a fresh browser session. Verify the company name, complete any email proof, sign out and sign in again. A second sign-in should return to the same workspace. Verify that canceling consent returns to the sign-in page. Do not share callback URLs, authorization codes or session cookies.

- Joju identifies returning users by provider, issuer and subject. A linked account must be verified and still have a workspace membership. A change to the provider’s email leaves the Joju address unchanged.
- New users with [Google-verified Gmail or Google Workspace addresses](https://developers.google.com/identity/gsi/web/guides/verify-google-id-token) may complete registration directly. Other addresses require a Joju email code.
- Microsoft’s [email and username claims](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference) can change. Joju checks the [tenant and signing key issuer](https://learn.microsoft.com/en-us/entra/identity-platform/access-tokens#validate-the-issuer) and requires a code to prove mailbox access before creating an account.
- For an existing email, Joju requires a code sent to the verified mailbox before linking a new provider. An existing unverified account must first complete verification with its original sign-in method. A second identity from the same provider cannot replace an existing link.

For development, set `PUBLIC_URL` to the exact local origin, such as `http://localhost:5000`, and register the matching callback under the development client. Run `python -m pytest tests/test_oidc.py` for offline checks using locally signed tokens and simulated provider responses.

If sign-in fails, confirm the web callback, the browser’s origin, the client ID and secret, and the credential expiry. Start over after ten minutes. To temporarily hide a provider, clear its credentials and restart the service. Plan for users who rely on that provider before disabling it or replacing its client ID.
