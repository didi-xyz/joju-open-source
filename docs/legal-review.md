# Operator review before deployment

The [public text](../app/legal_text.py) is a starting point for a Swiss installation. Each operator should review it against actual practices, applicable law and provider contracts. The MIT licence governs the software. Hosted service obligations depend on how the service is offered.

## Public identity and contact

1. Configure the installation’s HTTPS `PUBLIC_URL`. Set `OPERATOR_NAME`, `OPERATOR_ADDRESS` and `OPERATOR_COUNTRY` in deployment settings. Keep `OPERATOR_WEBSITE` empty or use the same origin. The operator's identity is public on the five information pages. Keep personal details out of the repository, images, example environments and test records.
2. Set the private `ADMIN_EMAIL` and enrol the owner to receive requests at `/admin/privacy`. Requests contain email, topic, language and time. Check the inbox regularly, verify identities before disclosing account information and close completed requests. A closed request is removed. Pending requests expire after 30 days. Verify scheduled cleanup and separate retention in your mailbox.
3. An optional `OPERATOR_CONTACT` publishes a monitored address. With no administrator, production requires this address and the form is disabled. An automated system sender is unsuitable for replies. Review the [Swiss information duty](https://www.edoeb.admin.ch/en/duty-to-provide-information) and any applicable [online commerce obligations](https://www.kmu.admin.ch/en/statutory-obligations-swiss-and-european-e-commerce-laws), including whether a public postal address and email are required.
4. An environment-managed identity supersedes older database profiles. Incomplete values block release. Review any prior operator records separately. Removing display access does not erase backups or historical copies.

## Data and service commitments

- Visit `/about`, `/impressum`, `/privacy`, `/terms`, `/dpa` and the contact section in German, French, Italian and English. Independent deployments use neutral service and provider descriptions. Supply specifics via `OPERATOR_PROCESSING` or adapt the translated text. The extra field is displayed verbatim in every language.
- List hosting, network protection, logs, backups, email, identity and optional receipt recognition providers. Verify locations, subprocessors, retention and [international transfers](https://www.edoeb.admin.ch/en/cross-border-transfer-of-personal-data). Document contracts, safeguards, incident handling and assistance to the business. Check [outsourcing guidance](https://www.edoeb.admin.ch/en/outsourcing-of-data-processing).
- Verify that guest invoice generation, temporary demos, API sandbox, usage counters, recovery drafts and shared links behave as described. Account closure removes active records for owned workspaces. Plan for other recipients’ copies, statutory retention, backup rotation and reapplying deletions after a restore.
- Review VAT, payroll, retention and employee confidentiality obligations. Confirm liability wording under [Swiss contract law](https://www.fedlex.admin.ch/eli/cc/27/317_321_377/de#art_100). Assess other applicable laws, including GDPR where relevant. A hobby project can still have duties to its users.

## Version and release checks

Keep a dated copy of every approved language version. Update the constants in [agreements.py](../app/agreements.py) for changes to terms, the processing agreement or the privacy notice. Run the following from the checkout to see the edition for this build.

```sh
python -c "from app.agreements import edition; print(edition())"
```

Only after approval, set `LEGAL_REVIEWED_VERSION` in the deployed environment to that exact output. The release command runs migrations before checking the configured edition and operator. Verify backups and rehearse the release on a disposable database first.

A founder accepts the terms and processing agreement. Invited staff accept the terms. Material changes prompt affected interactive users to review the new edition. Export, closure, legal information and sign-out remain available. Changes to the privacy notice alone do not record renewed consent. Decide separately how to notify inactive customers and manage existing automation and API grants.

Migration `e98c3a187a16` adds per-user acceptance version and UTC timestamp records. It does not infer prior consent. Account export includes the history and account deletion removes it. Review evidence retention and authority to act for each business. A populated acceptance history blocks the downgrade. Prefer a forward migration for corrections.
