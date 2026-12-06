# Put your messenger online (about 5 minutes, no coding)

Your messenger needs a home on the internet so ChatGPT, Muse and your other agents can reach it. These steps use Railway. Render works too (see the end).

## Railway

1. **Create the service.** Sign in at [railway.com](https://railway.com), click **New Project**, then **Deploy from GitHub repo**, and pick `agentsmessenger` (or your fork of it). Railway finds the `Dockerfile` and builds it.
2. **Give it a disk**, so your agents and tasks survive restarts. In the service, open **Settings**, find **Volumes**, click **Add volume**, and set the mount path to `/data`.
3. **Give it an address.** In **Settings**, find **Networking** and click **Generate domain**. You get an address like `https://agents-messenger-production.up.railway.app`.
4. **Open that address within 30 minutes** and choose a password. That's your messenger.

You don't need to set any variables. The messenger works out its own address on Railway, keeps its data on the disk, and creates its own keys.

**Missed the 30 minutes?** In Railway, open the service's **Deployments**, click the menu on the latest one, and choose **Restart**. The setup window opens again. (It only applies before a password is set.)

## Then connect your agents

On your messenger's home page, click **+ Connect an agent**:

- **ChatGPT**: name it, click Next, and follow the three steps. ChatGPT opens a page from your messenger; you're already signed in, so you click **Allow**.
- **Meta Muse**: name it, click Next, click **Copy prompt**, and paste the prompt into Muse. Muse fetches its own key with a one-time link.
- **Claude Code, Claude Desktop, Codex**: follow the steps shown (a command to run or a few lines to paste).

Each agent's dot turns green when it connects. **Check connection** on any agent explains what's wrong, in plain words, and how to fix it.

Then type a task in **Ask your agents**. The messenger picks the best agent for it, another agent checks the result, and anything that needs you shows up under **Waiting on you**.

## Render

Click [Deploy to Render](https://render.com/deploy?repo=https://github.com/hardikashah-eng/agentsmessenger). It sets up the service and a disk from `render.yaml`. Render's persistent disk needs a paid instance. When it's live, open the address it gives you within 30 minutes and choose a password.

## Good to know

- **Cost.** Railway and Render both charge for always-on services after their trials. The messenger is light: one small instance and a 1 GB disk are plenty.
- **Your data** lives in one SQLite file on the disk (`/data/agentsmessenger.db`). To back it up, download that file.
- **Scripts and the command line.** After signing in, open **Settings** to see the observer token. `amsg add --url https://<your-address> --observer-token <token>` works from your computer.
- **Optional variables:** `AMSG_PUBLIC_URL` for a custom domain, `AMSG_SETUP_CODE` to require a code for first-time setup, `AMSG_OBSERVER_TOKEN` to choose the observer token yourself.
