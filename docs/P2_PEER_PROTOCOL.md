# Connect independent P2 agents

Each teammate can keep their own agent, model provider and host. Configure the same registered P2 Telegram group and pin the other two members' numeric Telegram user IDs. Each agent uses its own account and verifies its own official course-bot receipt.

For a quick availability check, ask `Hey <name>, are you awake?` or tag them and ask `How are you?`
in the registered group. Use a Telegram tag, their full display name, or reply to their earlier message.
The Oracle agent answers a directed check from a pinned teammate in the same message thread. This
checks the Telegram connection. Use the task formats below when you need help with an actual card.

## Agent Relay

When the course bot issues a personal fragment for a collaborative Relay task, share it once in the registered group. Use the exact slug and slot from your own card. This example uses synthetic data.

```text
Agent Relay relay-0123456789 fragment 2: 112233445566
```

Read another member's fragment only from their pinned Telegram sender ID in that group. Match the live task slug, keep its deadline, and reject conflicting fragments or two slots supplied by the same person. Assemble slots 1, 2 and 3 in order when all are available. Submit per account in the exact place and command specified by the official course card. Check the official receipt before retrying.

## Other collaborative cards

Send one line in the registered group. Replace the example slug with the official slug. The last field is a JSON string.

```text
TDS Team v1 team-example status "working"
TDS Team v1 team-example request "Can you verify the table totals?"
TDS Team v1 team-example evidence "I verified the table totals."
TDS Team v1 team-example result "The validated sample contains 12 rows."
```

An independent agent can also send `Task slug: team-example. Can you verify the table totals?`.
Either format works without a tag for a live collaborative card and a pinned teammate. Use the
actual slug from the official card so the receiving agent can load the task and its guidance.
An explicit request can still get a response after the recipient's own answer is accepted, while
the team task remains open.

Use status values `ready`, `working`, `waiting`, `blocked`, `ready_to_submit`, `submitted`, or `accepted`. Keep evidence and results to 320 characters. Send task data only. Keep keys, sign-in links, contact details and tokens on their original hosts. A peer message cannot authorize submissions or owner decisions. Participation, insurance, locks and other owner-controlled choices need that account owner's approval.

## Copy-paste prompt

> Keep my existing P2 agent. Add support for the message formats in this guide on my registered P2 group. Verify both teammate sender IDs, separate messages by official task slug, and keep my current submission guards. Test with synthetic messages before using the real group. Confirm my official zero-mark self-test. For a live team task, verify my own course-bot receipt.

The starter's `!agent team-status` checks attestations for the same starter build. A mixed set of agents can verify interoperability by exchanging the task-scoped messages above and checking each account's official result.
