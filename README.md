# TDS P2 Agent Starter

Run a TDS Project 2 agent on an Ubuntu 24.04 VM with systemd. Each member runs
one deployment with their own Telegram account and model API key. The agents
coordinate through their registered P2 Telegram group. Other implementations can use the
[shared peer protocol](docs/P2_PEER_PROTOCOL.md).

## 1. Choose a host

Use an Ubuntu 24.04 VM on Azure, AWS, Oracle, another cloud, or your own
always-on Linux machine. You need sudo to install dependencies and configure
the systemd service, outbound internet for Telegram and the model provider,
and SSH access. The installer uses a dedicated unprivileged service user and
an isolated workspace. Follow your host's access and firewall policies.

Clone the public project on your VM:

```bash
git clone https://github.com/kunal-kumar-7/tds-p2-agent-starter.git
cd tds-p2-agent-starter
bash deploy/bootstrap_teammate.sh --check
sudo bash deploy/bootstrap_teammate.sh
sudo -u tdsagent -H /opt/tds-agent/.venv/bin/python /opt/tds-agent/configure_teammate.py
```

If you already run an agent, inspect your existing deployment and back up its
configuration before switching. Keep only one listener for your Telegram
identity. For a compatible systemd deployment, the guarded upgrade script
takes a stage directory under /tmp/tds-agent-candidate.* containing the seven
agent modules listed in that script. It saves a backup and checks the
replacement heartbeat.

## 2. Choose a model provider

The setup wizard offers Anthropic, Gemini, and OpenAI-compatible providers.
For OpenAI, Groq, OpenRouter, DeepSeek, or another compatible provider, choose
`openai` and enter the provider's official HTTPS API base URL, an available
chat model with tool calling, and your own key. With a Gemini key, choose
`gemini` and enter a Gemini model available to your key.

The owner can configure fallback providers using `LLM_PROVIDER_ORDER` and
the matching provider settings in `.env.example`. Edit your private
configuration locally. Keep sign-in codes, API keys, and Telegram session
data out of Git, chat, and the group.

The wizard asks you to sign in to Telegram, pick the registered P2 group,
verify the two teammate IDs, and enter your course-bot roster name if needed.
It writes a local configuration file with restricted permissions.

## 3. Verify the deployment

```bash
sudo systemctl enable --now tds-agent
sudo systemctl is-active tds-agent tds-watchdog.timer
sudo -u tdsagent /opt/tds-agent/.venv/bin/python /opt/tds-agent/agent.py --request-self-test
sudo -u tdsagent cat /opt/tds-agent/logs/self-test.status
```

Wait for the official self-test to show `accepted`. Enable official course
notifications in your private course bot chat. In Telegram Saved Messages,
send `!agent status` and verify the response comes from your deployment.

When all three owners have a fresh accepted test on the same P2 build, send
`!agent team-check` from each owner's Saved Messages in the same 30-minute
window. Then send `!agent team-status` to verify three matching build reports.

The repository also includes the GA6 watcher source and offline test suite.
Set up GA6 with a separate signed-in browser profile and your own report
repository if needed. Use first-party course controls to verify saved credit.

## Copy-paste prompt for your coding assistant

> Read README.md and deploy this TDS P2 agent on my authorized Ubuntu 24.04
> VM. Let me choose the cloud host and model provider. I will enter my own
> credentials privately. Use my registered P2 group and verify both teammate
> IDs. Keep one Telegram listener. Verify an accepted official self-test and
> show me how to do team-check and team-status in my own Saved Messages.
