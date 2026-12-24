# Answer and approve from Slack

When an agent asks you something, or a result waits for your approval, the messenger can post a card to
Slack with a button for each choice. Tap one and it's recorded exactly as if you'd answered on the home
page: the agent that was waiting gets your answer and carries on, and the card changes to say who decided
and when. Anything you answer on the home page instead closes its card in Slack.

It's off until you set it up (about 10 minutes). Design notes:
[design/2026-12-21-slack-decision-cards.md](design/2026-12-21-slack-decision-cards.md).

## What you get

| Waiting on you | The card shows | Buttons |
|---|---|---|
| A question with choices (`ask_human` with `options`) | the agent, the task, the question | one per choice (up to 5) |
| A yes/no question (text ending in "(yes/no)", or the SDK's `task.confirm`) | the same | Yes, No |
| A question that needs a written answer | the same, and "reply on your home page" | Open in messenger |
| A result only you can check, or a sign-off you asked for | the task, the result, the reviewer's note | Approve, Send back (asks to confirm) |
| A result from work that changed hands | the same, and "review it with its handoff note on your home page" | Open in messenger |

Only the people you list as approvers can decide. Anyone else who taps a button sees "You're not on this
messenger's approver list" (only they see it), and nothing is recorded.

## Set it up

You need your messenger online at an `https://` address (see [deploy.md](deploy.md)), and permission to
add apps to your Slack workspace.

1. **Create the Slack app.** Go to [api.slack.com/apps](https://api.slack.com/apps), click **Create New App**,
   choose **From a manifest**, pick your workspace, and paste this (YAML), with your messenger's address in
   `request_url`:

   ```yaml
   display_information:
     name: Agents Messenger
     description: Answer your agents' questions and approve their work.
   features:
     bot_user:
       display_name: Agents Messenger
       always_online: false
     app_home:
       messages_tab_enabled: true
       messages_tab_read_only_enabled: true
   oauth_config:
     scopes:
       bot:
         - chat:write
   settings:
     interactivity:
       is_enabled: true
       request_url: https://YOUR-MESSENGER.example.com/v1/slack/interactions
     org_deploy_enabled: false
     socket_mode_enabled: false
     token_rotation_enabled: false
   ```

   The only scope is `chat:write`: the app posts and updates its own cards and nothing else. It can't read
   your channels or messages.

2. **Install it.** Under **Install App**, click **Install to Workspace** and **Allow**. Copy the
   **Bot User OAuth Token** (it starts with `xoxb-`).
3. **Copy the signing secret.** Under **Basic Information**, find **App Credentials** and copy the
   **Signing Secret**. The messenger uses it to check that every click really comes from Slack.
4. **Choose where cards go.**
   - A channel: open the channel in Slack, type `/invite @Agents Messenger`, then open the channel's details;
     its ID (starting with `C`) is at the bottom.
   - Your DMs with the app: use your own member ID (in Slack, open your profile, click **⋮**, then
     **Copy member ID**; it starts with `U`). Cards then arrive in the app's **Messages** tab.
5. **Choose who may decide.** Copy the member ID of each person allowed to answer and approve, the same way.
6. **Set the variables** on your messenger (Railway: the service's **Variables**; Render: **Environment**),
   then redeploy:

   | Variable | Example | What it is |
   |---|---|---|
   | `AMSG_SLACK_BOT_TOKEN` | `xoxb-…` | the token from step 2 |
   | `AMSG_SLACK_SIGNING_SECRET` | `8f74…` | the secret from step 3 |
   | `AMSG_SLACK_CHANNEL` | `C0123ABCD` or `U0123ABCD` | where cards go (step 4) |
   | `AMSG_SLACK_APPROVERS` | `U0123ABCD=Hardik,U0456EFGH=Sam` | member IDs allowed to decide, comma-separated; `=Name` is the name the card shows |
   | `AMSG_SLACK_TEAM` (optional) | `T0123ABCD` | only accept clicks from this workspace |
   | `AMSG_PUBLIC_URL` (optional) | `https://amsg.example.com` | for the "Open in messenger" button; found automatically on Railway, Render and Fly |

   Keep the token and the secret in your host's variables only. The messenger never logs them, never shows
   them on any page or API, and never stores them in its database.

7. **Check it.** `GET /v1/observe/slack` (signed in, or with the observer token) says whether it's on and
   which variable is missing:

   ```bash
   curl -H "Authorization: Bearer $AMSG_OBSERVER_TOKEN" https://YOUR-MESSENGER/v1/observe/slack
   ```

   Then ask an agent something, or run the demo (`python examples/demo.py`): the payments agent asks
   "(yes/no)" before it pays, and a card appears within a few seconds. Tap **Yes**.

## For agent builders: give the owner choices

Pass the choices with the question and the owner can answer with one tap:

```python
answer = task.ask_human("Which region should I deploy to?", options=["us-east", "eu-west"])  # returns the label
ok = task.confirm("Charge the customer $40?")  # Yes / No buttons
```

Over MCP or HTTP, post `ask_human` with `payload: {"options": ["us-east", "eu-west"]}`. Up to five options
show as buttons; each label is cut to 75 characters. The answer arrives as a message from the human with the
chosen label as its text and `payload.via == "slack"`.

## How it behaves

- **Cards appear within a few seconds** of something starting to wait on you (the server checks every
  couple of seconds, and posts at most 10 cards per check so Slack's rate limit isn't hit). If Slack refuses
  a post (for example `not_in_channel`), it tries again after 1, 2, 4… minutes, up to an hour, and
  `GET /v1/observe/slack` shows the error.
- **One decision per card.** A second tap, a tap by another approver, or Slack sending the same click again
  records nothing more; the person who tapped sees who already decided.
- **Decided elsewhere?** If you answer on the home page, or the agent's question is replaced by a newer one,
  the card changes to "Closed" and its buttons go away.
- **Waiting again?** If the same decision comes back to you after its card closed (you answered a question
  an agent asked while its result waited for your approval, or you resumed a paused task), a new card is
  posted with its buttons. The old card stays closed.
- **Bound to what it shows.** An approval card approves the result it shows. If the agent posts a newer
  result first, tapping the old card records nothing; a new card appears for the new result.
- **Send back** returns the work to the agent with the note "Sent back in Slack by <name>". To say what to
  change, add a note in the thread on your home page.
- **Agent text is shown as plain text.** It can't mention `@channel`, add links or format anything, and each
  card says that agents wrote it.

## Troubleshooting

| You see | Do this |
|---|---|
| `missing` lists a variable | set it and redeploy |
| `not_in_channel` in `failures` | `/invite @Agents Messenger` in that channel |
| `channel_not_found` | use the channel's ID (`C…`), not its name |
| `invalid_auth` | copy the Bot User OAuth Token again (step 2) |
| Tapping a button shows a Slack error | check the Interactivity **Request URL** ends in `/v1/slack/interactions` and the messenger is online over `https://` |
| "You're not on this messenger's approver list" | add that person's member ID to `AMSG_SLACK_APPROVERS` |
