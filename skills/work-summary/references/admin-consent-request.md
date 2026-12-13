# Admin consent request

Use this when a mailbox is `skipped` with `admin consent required` (`AADSTS65001` or `AADSTS90094`). Send it to the client's IT or Microsoft 365 admin. Fill in the angle-bracket values; delete the scopes that the mailbox does not use (`Chat.Read` only when `teams` is on, the two meeting scopes only when `transcripts` is on).

---

Subject: Request to approve read-only access for a work-summary tool (Microsoft Graph)

Hello,

I use a small local tool that builds my weekly work summary and timesheet from my own mailbox, calendar, and Teams. To read them it signs in as me through Microsoft Graph, and your tenant asks for an administrator to approve it first.

**The application**

- Name: Microsoft Graph Command Line Tools (a Microsoft public app). If you cannot approve that app, I can use an app registration that you create: please send me its application (client) ID. <Replace with the configured `client_id` when the mailbox sets one.>
- Application (client) ID: `14d82eec-204b-4c2f-b7e8-296a70dab67e`
- Account: <my address, for example name@client.com>

**The permissions (delegated, read-only)**

| Permission | Why |
|---|---|
| `Mail.Read` | List the mail I sent and the mail in my own conversations, for my weekly report |
| `Calendars.Read` | List my meetings, for the report and my timesheet |
| `Chat.Read` | List the Teams messages I sent, for the report |
| `OnlineMeetings.Read` | Find my Teams meetings by their join link |
| `OnlineMeetingTranscript.Read.All` | Read the transcripts of the meetings I organized, for meeting notes |

These are delegated permissions: the tool acts only as me, can see only what I can already see, and has no access of its own. It writes nothing: it does not send, change, or delete mail, events, or chats. Nothing is sent to a third party: the data stays on my computer, and the sign-in tokens are not written to disk in plain text unless I opt in.

**How to grant consent**

- For everyone in the tenant: sign in as a Global Administrator or Privileged Role Administrator, open `https://login.microsoftonline.com/<tenant domain>/adminconsent?client_id=<application (client) ID>`, review the permissions, and accept. Or in the Microsoft Entra admin center: Enterprise applications, find the application, Permissions, Grant admin consent.
- For me only: in the Microsoft Entra admin center, under Enterprise applications, open the application, then Users and groups, assign my account, and approve the permissions for that assignment (or tell me which approval workflow to use).
- If the application is blocked for my account (`AADSTS50105`), please assign it to me or allow it, or send me the ID of an approved app registration with the permissions above.

You can revoke the access at any time by removing the application under Enterprise applications.

Thank you,
<name>
