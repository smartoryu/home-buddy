# Run the finance bot on an old Android phone — a guide for beginners

This guide takes you from **nothing** to a **Telegram bot that tracks your household's spending,
running 24 hours a day on an Android phone** you no longer use. You do not need to be a
programmer. You do need patience and the ability to copy and paste.

> **How long?** Plan for **3 to 4 hours** the first time, with breaks. Most of that is waiting for
> downloads. **Cost:** nothing, except electricity (a phone on a charger uses about as much as a
> night light) and, if you choose to, a few cents a month for the AI service.

---

## Contents

0. [What you are building](#0-what-you-are-building)
1. [What you need](#1-what-you-need)
2. [How to read this guide](#2-how-to-read-this-guide-and-the-computer-terminal)
3. [Create your bot on Telegram](#part-1--create-your-bot-on-telegram-10-minutes)
4. [Get an AI key (optional)](#part-2--get-an-ai-key-optional-5-minutes)
5. [Prepare the phone](#part-3--prepare-the-phone-20-minutes)
6. [Install the apps on the phone](#part-4--install-the-apps-on-the-phone-15-minutes)
7. [Prepare your computer](#part-5--prepare-your-computer-10-minutes)
8. [Stop Android from switching the bot off](#part-6--stop-android-from-switching-the-bot-off-10-minutes)
9. [Make the phone reachable from your computer](#part-7--make-the-phone-reachable-from-your-computer-15-minutes)
10. [Install the database](#part-8--install-the-database-10-minutes)
11. [Install the bot's software](#part-9--install-the-bots-software-20-minutes)
12. [Tell the bot its secrets](#part-10--tell-the-bot-its-secrets-5-minutes)
13. [Make everything start by itself, and start the bot](#part-11--make-everything-start-by-itself-and-start-the-bot-10-minutes)
14. [Try it out](#part-12--try-it-out)
15. [Alerts and backups](#part-13--alerts-and-backups)
16. [Everyday use](#part-14--everyday-use)
17. [When something goes wrong](#when-something-goes-wrong)
18. [Moving existing data from another server (optional)](#moving-existing-data-from-another-server-optional)
19. [Glossary](#glossary--what-the-words-mean)

> **About this guide's accuracy.** The commands in Parts 6 and 8–11 (hardening, database, Debian,
> bot software, migrations, services, watchdog) were run on a real Samsung Galaxy A34 (Android 16)
> in December 2026, and are the ones that worked. Some things were **not** exercised end to end,
> and are marked *(not yet tested on a phone)*:
> - chatting with the bot in Telegram (Part 12). The bot itself has been started with a real token
>   and verified healthy, and the "force-quit and it comes back" tests passed, but the chat steps
>   (`/start`, saving an expense, `/laporan`) were not walked through;
> - the *real* private key and a backup restored on a *new* phone (Part 13.2 and
>   "Restoring after a disaster"). The backup itself was tested on the phone: a real encrypted file
>   reached Telegram, the wrong key was refused, the right key opened it, and it restored into a
>   scratch database with every table matching. The alerts and the daily summary (Part 13.1) were
>   tested too: each message type was triggered for real;
> - how the phone behaves after a reboot;
> - **Part 7 as written.** The author connected through the USB cable with a key instead of the
>   Wi-Fi + password route described here. The commands are standard Termux/OpenSSH ones, but that
>   exact route has not been walked through.
>
> If something differs on your phone, check [When something goes wrong](#when-something-goes-wrong).

---

## 0. What you are building

**The bot.** A *Telegram bot* is a small program that has its own Telegram account. You chat with
it like with a friend. Here, you send it `makan siang 45rb` ("lunch 45k") or a photo of a receipt,
and it records the expense. Ask it for `/laporan` and it sends back the month's totals and a chart.

**The server.** A bot is a program, and a program has to run on *some* computer that is always on.
A computer that runs programs for you around the clock is called a **server**. Renting one from a
company is called a **VPS** (*virtual private server*) and costs a few dollars a month.

**The idea of this guide.** Instead of renting a server, we turn **an old Android phone** into one.
A phone is a perfectly good small computer that already has a battery (a built-in power-cut
protection), Wi-Fi, and typically several GB of memory — often more than a cheap VPS.

```
                 your family's Telegram apps
                          │
                          ▼
                  Telegram's servers  ◀──── the bot asks "any new messages?" every moment
                          ▲                 (so you never need to open anything on your router)
                          │
   ┌──────────────────────┴───────────── the old Android phone (plugged in, at home) ──┐
   │  the bot  ──▶  the database (where every expense is stored)                       │
   │  watchdog (checks the bot is alive)    backups (copies of your data, off the phone)│
   └────────────────────────────────────────────────────────────────────────────────────┘
```

**Why this is safe for your home network.** The bot reaches *out* to Telegram. Nothing from the
internet reaches *in* to your phone, so you do not open any "ports" on your router.

**Honest limits.**
- If the power or Wi-Fi goes out, the bot pauses. Telegram keeps your unread messages for about a
  day, so nothing you sent is lost; the bot catches up when it is back.
- After the phone **restarts** (a power blip, an update), it will not start the bot until someone
  **unlocks the screen once**. That is how Android protects your data, and it cannot be switched
  off without weakening security. This guide assumes the phone stays at home and you can unlock it.
- This is for a household, not a business. Do not run anything critical on it.

---

## 1. What you need

**Hardware**
- [ ] An **Android phone** you do not use daily (this guide was tested on a Samsung Galaxy A34;
      any Android 10+ phone with a few GB free works). It does **not** need to be "rooted" — that
      is an advanced modification you do **not** want to do.
- [ ] Its **charger and cable**, and a **second USB cable** to connect it to your computer.
- [ ] A **computer** (Mac, Linux, or Windows with *WSL* — see [Part 5](#part-5--prepare-your-computer-10-minutes)).
- [ ] **Home Wi-Fi**, the same one for the phone and the computer.

**Accounts (all free)**
- [ ] A **Telegram** account.
- [ ] A **GitHub** account is *not* required — the code is public.
- [ ] *(Optional, Part 2)* an account with an AI service, for reading receipt photos.
- [ ] Alerts and backups need **no extra account**: they use the Telegram bot you create in Part 1.

**Where the code is:** <https://github.com/smartoryu/home-buddy>

---

## 2. How to read this guide (and the computer "terminal")

**The terminal.** Many steps ask you to type *commands*: lines of text that tell the computer what
to do. You type them into a window called the **terminal**.
- **Mac:** press <kbd>⌘</kbd>+<kbd>Space</kbd>, type `Terminal`, press Enter.
- **Linux:** search your apps for "Terminal".
- **Windows:** install *WSL* (Windows Subsystem for Linux — a Linux terminal inside Windows):
  open PowerShell as administrator, run `wsl --install`, restart, then open "Ubuntu" from the Start
  menu. Use that window for everything on the computer.

**Copy and paste.** Commands are shown in grey boxes. Copy the *whole box*, paste it into the
terminal, and press <kbd>Enter</kbd>. Do not retype by hand; one wrong character changes the
meaning.

**Where am I typing?** Steps are marked with where to do them:

| Mark | Meaning |
| --- | --- |
| 🖥️ **On the computer** | in the computer's own terminal |
| 📱 **On the phone** | tapping or typing on the phone itself |
| 🔗 **On the phone, through the computer** | you type on the computer, but the commands run *inside the phone*. You get there in [Part 7](#part-7--make-the-phone-reachable-from-your-computer-15-minutes). From then on you will almost never touch the phone. |

**Words in `<ANGLE BRACKETS>`** are blanks for you to fill in (like `<YOUR_PHONE_IP>`). Replace the
whole thing including the brackets.

**Passwords are invisible.** When a terminal asks for a password, nothing appears as you type — not
even dots. That is normal. Type it and press Enter.

**"What you should see"** boxes tell you what success looks like. If your screen is different, stop
and look at [When something goes wrong](#when-something-goes-wrong) before continuing.

**Treat these like passwords:** your Telegram *bot token* (Part 1), any *API key* (Part 2). Anyone
who has the token controls your bot. Never post them in a chat, a screenshot, or a public place.

---

## Part 1 — Create your bot on Telegram (10 minutes)

📱 **On the phone or the computer, in the Telegram app.**

1. Open Telegram and search for **@BotFather** (it is Telegram's official bot-making bot; it has a
   blue check mark). Open the chat and tap **Start**.
2. Send: `/newbot`
3. It asks for a **name** — what people see. Example: `Home Buddy`.
4. It asks for a **username** — it must be unique across all of Telegram and **end in `bot`**.
   Example: `homebuddy_ayu_bot`. If it is taken, try another.
5. BotFather replies with a message containing a **token**, like `8123456789:AAH…` (a long string
   with a colon in the middle).

> **The token is the key to your bot.** Copy it somewhere private for the next few minutes (for
> example, a note on your phone that you delete afterwards). If it ever leaks: in BotFather send
> `/mybots` → choose your bot → *API Token* → *Revoke current token* to get a new one.

6. **Find your own Telegram number.** The bot recognises people by a number, not a name. Open
   **@userinfobot**, tap Start, and it replies with your `Id` (for example `123456789`). Write it down.

**What you should see:** a token (long text with a colon) and your numeric Id.

> **A tip before you start for real: use a test bot first.** Telegram allows **only one copy of a
> bot to run at a time** for a given token. If you already run this bot somewhere else (a rented
> server, your laptop), starting it on the phone makes *both* stop working. If you are not sure,
> create a **second bot** with BotFather now, use its token in this guide, and swap to the real
> token once everything works.

---

## Part 2 — Get an AI key (optional, 5 minutes)

**What is an AI key, and do I need one?** The bot can read a *photo of a receipt* and understand
messy sentences. It does that by sending the text or image to an **AI service** (a company that
runs a language model). To prove you are allowed to use it, the service gives you a secret
password called an **API key** (*API* = the way one program talks to another).

**You can skip this.** Without a key the bot still works: you type `makan siang 45rb` and it
reads the amount and date from your own words using simple rules. You only lose receipt photos and
the smarter understanding. You can add a key later.

If you want it: create an account at one of these, add a few dollars of credit (a household uses
very little — typically cents a month), and create an API key.

| Service | Name to use when you add the key (Part 11.3) |
| --- | --- |
| DeepSeek | `deepseek` |
| Google Gemini | `gemini` |
| OpenAI | `openai` |
| OpenRouter | `openrouter` |

Copy the key somewhere private, like the token. You will add it in Part 11.3, once the helper
command that does it for you is installed.

---

## Part 3 — Prepare the phone (20 minutes)

📱 **On the phone.** If the phone has valuable data, back it up or factory-reset it first. A clean
phone with just a Google account (or none) is ideal. Connect it to your **home Wi-Fi** and update
Android if it offers.

### 3.1 Turn on "Developer options"

**What is this?** A hidden settings menu for people building apps. We need one switch in it, so
your computer is allowed to send the phone a few instructions over a USB cable.

1. **Settings → About phone → Software information.**
2. Tap **Build number** **7 times** quickly. The phone says *"Developer mode has been enabled"*.
3. Go back to **Settings**. At the very bottom there is now **Developer options**.
4. Inside it, turn on:
   - **USB debugging** — lets the computer talk to the phone over the cable (*debugging* is the
     technical name for "the developer tool connection").
   - **Stay awake** — the screen stays on while charging. (You can turn the *screen brightness*
     down; the phone itself keeps running.)

*Other brands* (Xiaomi, Oppo, …): the menu is in the same place; the names differ slightly.

### 3.2 Protect the battery

A phone that is **always plugged in** wears its battery faster, and a swollen battery is a fire
risk. Most phones can stop charging at a set level:

- **Samsung:** **Settings → Battery → Battery protection → Maximum 80%** (or *Basic / Maximum*).
  Choose the maximum protection offered; 90% was used when testing this guide.
- **Others:** look for "Protect battery", "Optimised charging", or "Charging limit".

Also: **place the phone where it can stay cool and uncovered** — not under a pillow, not in direct
sun, not in a closed drawer. Look at it once a month; if the back bulges or it feels hot, stop and
replace the battery.

### 3.3 Let apps run in the background

**Why?** Android is designed to save battery by **freezing background apps**. That is exactly what
would kill the bot. We must explicitly tell Android "this one is allowed to keep working."

On **Samsung** (do this *after* Part 4 installs the apps; menu names vary a little between
One UI versions, so use the search box at the top of Settings):
- **Battery → Background usage limits** → turn **off** *Put unused apps to sleep*, and make sure
  **Termux** is not in the *Sleeping apps* or *Deep sleeping apps* lists.
- **Device care → Auto optimization → Auto restart → off** (on phones that have it).
- **Software update → Auto download over Wi-Fi → off.** Update on your own schedule, so the phone
  never restarts at 3 a.m. by surprise.

On **other brands**, search settings for "battery optimisation", "background restrictions" or "auto
start" and allow **Termux** (installed next).

### 3.4 Give the phone a lock, and keep it at home

Keep the screen lock (PIN) on: the phone will hold your household's financial notes. Keep it
somewhere safe at home.

---

## Part 4 — Install the apps on the phone (15 minutes)

📱 **On the phone.**

**Why not the Play Store?** We need an app called **Termux**. It gives the phone a *terminal* — a
place to run commands, like a computer — and a small Linux system. The version on Google Play is
**outdated and broken**. The up-to-date one comes from **F-Droid**, an alternative app store for
free software.

1. On the phone's browser, open <https://f-droid.org> and tap **Download F-Droid**.
2. Open the downloaded file (`F-Droid.apk`). Android says it cannot install apps from this source.
   Tap **Settings**, switch on **Allow from this source**, go back, and tap **Install**.
   *(An APK is the installable file of an Android app.)*
3. Open **F-Droid**. Wait a minute for it to refresh its list (it shows a progress bar).
4. Search for and install, **one by one**:
   - **Termux** (the terminal)
   - **Termux:Boot** (starts things after the phone restarts)
   - **Termux:API** (lets scripts read the battery level and temperature)

   > All Termux apps must come from **the same place** (F-Droid). Mixing sources makes them refuse
   > to talk to each other.
5. **Open each of the three apps once** (Termux:Boot and Termux:API show an empty screen or a short
   message — that is fine). This registers them with Android.
6. Now go back to **Settings → Apps**, and for **Termux**, **Termux:Boot** and **Termux:API** set
   **Battery → Unrestricted** (Samsung wording; elsewhere "No restrictions").

**What you should see:** Termux opens to a black screen with `Welcome to Termux!` and a `$` prompt.

---

## Part 5 — Prepare your computer (10 minutes)

🖥️ **On the computer.** Open the terminal ([see above](#2-how-to-read-this-guide-and-the-computer-terminal)).

You need two tools:
- **git** — a tool for downloading and updating code. (The code lives in a *repository*, or *repo*:
  a folder with its whole history. *Cloning* means downloading a copy.)
- **adb** — *Android Debug Bridge*, the tool that sends instructions to the phone over the USB cable.

**Mac** (install [Homebrew](https://brew.sh) first if `brew` says "command not found"):
```bash
brew install git android-platform-tools
```

**Linux / Windows-with-WSL:**
```bash
sudo apt update && sudo apt install -y git adb openssh-client
```

Now download the project:
```bash
git clone https://github.com/smartoryu/home-buddy.git
cd home-buddy
```

> **WSL users:** WSL cannot always see a USB phone. If Part 6 says it finds no device, install
> *Android platform-tools for Windows*, run the `adb` commands from Windows PowerShell instead,
> or use a Mac/Linux computer for Part 6 only. Everything after Part 6 uses the network, not USB.

---

## Part 6 — Stop Android from switching the bot off (10 minutes)

**Why?** Android 12 and later include a safeguard (the *phantom process killer*) that
**force-quits** background programs. A server is *all* background programs. One script on your
computer changes a few phone settings so Android leaves them alone.

1. 📱 Plug the phone into the computer with the **USB cable**. If the phone asks
   *"Allow USB debugging?"*, tick **Always allow from this computer** and tap **Allow**.
2. 🖥️ Check the computer can see it:
   ```bash
   adb devices
   ```
   **What you should see:** a line with a code and the word `device`. If it says `unauthorized`,
   look at the phone and tap Allow. If the list is empty, try another cable (some cables only charge).
3. 🖥️ Run the script (still inside the `home-buddy` folder):
   ```bash
   ./infra/android/harden.sh
   ```

**What you should see**, ending with:
```
phantom monitor : false (want false)
phantom limit   : 2147483647 (want 2147483647)
stay awake      : 3 (want 3)
doze allowlist  : 2 termux package(s)
ok
```
(*Doze* is Android's deep-sleep mode; the allowlist exempts Termux from it.)

> **Do this again after every Android update.** Updates sometimes quietly reset these settings. It
> is safe to re-run any time. If you have *several* phones plugged in, tell it which:
> `ANDROID_SERIAL=<code from adb devices> ./infra/android/harden.sh`.

You can leave the USB cable plugged in or unplug it now; it is not needed again.

---

## Part 7 — Make the phone reachable from your computer (15 minutes)

**Why?** Typing long commands on a phone keyboard is miserable. We will set the phone up so you
can type on the **computer** and the commands run **in the phone**. The technology is **SSH**
(*Secure Shell*): an encrypted remote control for a terminal. The program on the phone that
answers is called **sshd** (the *SSH daemon* — "daemon" meaning a program that runs quietly in the
background waiting for requests).

### 7.1 📱 On the phone — a few commands in Termux

Open **Termux** and type these lines, **one at a time**, pressing Enter after each. (If a line asks
a question like *"Configuration file … modified, keep or replace?"*, just press Enter.)

```
pkg update
pkg upgrade -y
pkg install -y openssh termux-services
```

*`pkg` is Termux's app installer; "package" = one installable program. `upgrade` brings everything
to the latest version. **Do not skip it** — installing new packages on top of old ones is the
single most common reason this setup fails.* It may take a few minutes.

Choose a password for logging in remotely (you will not see characters as you type):
```
passwd
```

Now **close Termux completely** (swipe it away in the recent-apps screen) and **open it again**. This
lets the "services" helper start. Then:
```
sv-enable sshd
whoami
```
`sv-enable sshd` switches the remote-control program on and makes it start automatically in the
future. `whoami` prints your Termux **username** — something like `u0_a323`. **Write it down.**

### 7.2 📱 Find the phone's address

Every device on your Wi-Fi has an **IP address**: its street address on your home network, like
`192.168.1.23`. On the phone: **Settings → Connections → Wi-Fi →** tap the ⚙ next to your network →
**View more** (or "Advanced") → **IP address**. Write it down.

> Home routers sometimes give a device a *different* address after a restart. If a later step says
> "connection refused" or "timed out", look the address up again. (Optional fix: in your router's
> settings, "reserve" the phone's address.)

### 7.3 🖥️ On the computer — log in to the phone

```bash
ssh -p 8022 <YOUR_TERMUX_USERNAME>@<YOUR_PHONE_IP>
```
for example `ssh -p 8022 u0_a323@192.168.1.23`. (`-p 8022` is the "door number"; Termux uses 8022.)

The first time, it asks *"Are you sure you want to continue connecting?"* — type `yes` and Enter.
Then enter the password you chose.

**What you should see:** a prompt that looks like `~ $`. **You are now typing inside the phone.**
Whenever this guide says 🔗, this is where you are. To leave, type `exit`.

### 7.4 Replace the password with a key (recommended)

A **password** can be guessed; an **SSH key** is a long secret file that cannot. 🖥️ Open a **second**
terminal window on the computer (leave the first one logged in) and run:

```bash
ls ~/.ssh/id_ed25519.pub || ssh-keygen -t ed25519
ssh-copy-id -p 8022 <YOUR_TERMUX_USERNAME>@<YOUR_PHONE_IP>
```
(`ssh-keygen` creates your key pair — just press Enter through the questions; `ssh-copy-id` gives
the phone the public half.) Then check you can log in **without** a password:
```bash
ssh -p 8022 <YOUR_TERMUX_USERNAME>@<YOUR_PHONE_IP> echo it works
```
If it prints `it works`, you are set. We will turn the password off in Part 11.

**From here on, 🔗 = type in the terminal that is logged in to the phone.**

---

## Part 8 — Install the database (10 minutes)

🔗 **On the phone, through the computer.**

**What is a database?** A very organised filing cabinet. Every expense the bot records goes into
it. We use **PostgreSQL** ("Postgres"), a well-known free one.

First install the tools we will need (a few minutes):
```bash
pkg install -y postgresql proot-distro git cronie restic termux-api curl jq nano
```

Now create the database. This is a longer block — **copy the whole thing** (from `cat` to the final
`sh ~/setup-db.sh`) and paste it in one go:

```bash
cat > ~/setup-db.sh <<'EOF'
#!/data/data/com.termux/files/usr/bin/sh
set -eu
PGDATA="$PREFIX/var/lib/postgresql"
mkdir -p ~/logs ~/.config/home-buddy
chmod 700 ~/.config/home-buddy

# 1. create the empty database storage area
if [ ! -f "$PGDATA/PG_VERSION" ]; then
  initdb -D "$PGDATA" --data-checksums -E UTF8 --locale=C.UTF-8
fi

# 2. settings: only listen to this very phone (127.0.0.1 = "myself"), modest memory use
if ! grep -q '^# home-buddy' "$PGDATA/postgresql.conf"; then
cat >> "$PGDATA/postgresql.conf" <<'CONF'

# home-buddy
listen_addresses = '127.0.0.1'
port = 5432
shared_buffers = 256MB
max_connections = 20
work_mem = 4MB
maintenance_work_mem = 32MB
effective_cache_size = 1GB
log_min_duration_statement = 500
timezone = 'Asia/Jakarta'
CONF
fi

# 3. start it, then create a user and a database for the bot
pg_ctl -D "$PGDATA" -l ~/logs/pg-init.log -w start

# a random password, stored only on this phone
if [ ! -f ~/.config/home-buddy/pg-password ]; then
  head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 32 > ~/.config/home-buddy/pg-password
  chmod 600 ~/.config/home-buddy/pg-password
fi
PW="$(cat ~/.config/home-buddy/pg-password)"
psql -d postgres -qtAc "select 1 from pg_roles where rolname='homebuddy'" | grep -q 1 \
  || psql -d postgres -qc "create role homebuddy login password '$PW'"
psql -d postgres -qtAc "select 1 from pg_database where datname='homebuddy'" | grep -q 1 \
  || createdb -O homebuddy homebuddy

# 4. prove the bot's login works
PGPASSWORD="$PW" psql -h 127.0.0.1 -U homebuddy -d homebuddy -tAc "select 'database OK, PostgreSQL ' || split_part(version(),' ',2)"

# 5. stop it again: in Part 11 a supervisor will run it properly
pg_ctl -D "$PGDATA" -m fast stop
EOF
sh ~/setup-db.sh
```

> If you want a different time zone, change `Asia/Jakarta` in the block above (and later in Part 10)
> to yours, e.g. `Europe/London`.

**What you should see** near the end: `database OK, PostgreSQL 18.x` (the number may differ).

---

## Part 9 — Install the bot's software (20 minutes)

🔗 **On the phone, through the computer.**

**Why a second system inside the phone?** The bot's software is built for regular Linux. Termux is
Android's own flavour and cannot run it directly. So we install a small **Debian** (a popular Linux)
*inside* Termux, using a tool called **proot**. Think of it as a room inside the phone where Linux
programs feel at home. It shares the phone's network and storage, so it is not a heavy "virtual
machine".

### 9.1 Install Debian (a few minutes; it downloads about 100 MB)

```bash
proot-distro install debian
```
**What you should see:** progress, then it finishes without an error. Check:
```bash
proot-distro list
```
It lists `debian` as installed.

### 9.2 Download the bot and its libraries

This one command does it all (about 5 to 10 minutes). Paste it as one block:

```bash
proot-distro login debian --shared-tmp -- bash -c '
set -e
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq git ca-certificates curl tzdata >/dev/null

# uv: a tool that downloads the right Python and installs the libraries exactly as tested
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"

git clone -q -b main https://github.com/smartoryu/home-buddy.git /opt/home-buddy
cd /opt/home-buddy
uv python install 3.14
uv sync --frozen --no-dev --all-packages
echo
.venv/bin/python --version
echo "BOT SOFTWARE INSTALLED"
'
```

*Terms:* **Python** is the programming language the bot is written in. A **library** is ready-made
code the bot uses (for Telegram, for the database, …). `uv` installs Python and every library at
the exact versions the author tested (`--frozen` means "do not pick newer ones").

**What you should see** at the end: `Python 3.14.x` (any `3.14.` number is fine — but **not** `rc`,
which would mean a pre-release) and `BOT SOFTWARE INSTALLED`.

---

## Part 10 — Tell the bot its secrets (5 minutes)

🔗 **On the phone, through the computer.**

**What is a `.env` file?** A small text file of settings the bot reads on start-up (*env* is short
for *environment*). It holds your bot token and the database password, so it must stay private. The
file lives only on the phone, and the project is set up so it can never be uploaded by accident.

Paste this block. It will **ask you for two things**: your bot token (from Part 1) and your
Telegram id (also Part 1). Paste or type each and press Enter.

```bash
R="$PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy"
printf 'Paste your Telegram bot token, then press Enter: '; read -r TOKEN
printf 'Your Telegram id (number), then Enter: '; read -r ADMIN
PW="$(cat ~/.config/home-buddy/pg-password)"
umask 077
cat > "$R/.env" <<EOF
TELEGRAM_BOT_TOKEN=$TOKEN
TELEGRAM_ADMIN_IDS=$ADMIN
DATABASE_URL=postgresql+psycopg://homebuddy:${PW}@127.0.0.1:5432/homebuddy
AI_PROVIDERS_FILE=packages/hb-ai/providers.toml
DEFAULT_TIMEZONE=Asia/Jakarta
DEFAULT_CURRENCY=IDR
LOG_LEVEL=INFO
HEALTH_PORT=8080
QUICKCHART_URL=https://quickchart.io/chart
EOF
unset TOKEN ADMIN PW
chmod 600 "$R/.env"
echo "settings file written"
```

`TELEGRAM_ADMIN_IDS` means *only you* may create a new household in the bot (family members join
by invitation). Change `IDR`/`Asia/Jakarta` if you live elsewhere.

**Have an AI key from Part 2?** Do not add it here. Part 11.3 adds it with a helper command that
checks the key first and restarts the bot for you.

### 10.1 Create the tables in the database

A **migration** is a set of instructions that builds the database's tables (the "drawers" of the
filing cabinet). **Seeding** fills them with starting data — here, the default expense categories.

The database must be running for this, so start it briefly:
```bash
pg_ctl -D "$PREFIX/var/lib/postgresql" -l ~/logs/pg-init.log -w start
```
Then:
```bash
IR="proot-distro login debian --shared-tmp -- /opt/home-buddy/infra/android/in-repo.sh"
$IR .venv/bin/alembic -c packages/hb-db/alembic.ini upgrade head
$IR .venv/bin/python -m hb_db.seed
$IR .venv/bin/python scripts/healthcheck.py --db
```
*(Skip the `seed` line if you are restoring data from another server — see the last section.)*

**What you should see**, in order: lines ending `Running upgrade 0001 -> 0002, batch drafts`,
then `categories: 11 inserted`, then `PASS database — 14 tables, alembic 0002`.

Stop it again (a supervisor will run it from now on):
```bash
pg_ctl -D "$PREFIX/var/lib/postgresql" -m fast stop
```

---

## Part 11 — Make everything start by itself, and start the bot (10 minutes)

🔗 **On the phone, through the computer.**

You now have all the pieces. This step installs the **supervisor** — a program that starts the
database and the bot, restarts them if they crash, and starts them again after a reboot. The
supervisor is called **runit**; each program it looks after is a **service**. It also installs:
- a **watchdog**: every 2 minutes it asks the bot "are you alive?" (a **health check**), restarts
  it after 3 misses, and **messages you on Telegram** about real problems (Part 13);
- a **daily summary** message at 08:00;
- a **scheduled backup** at 02:30, every 14 days (set up properly in Part 13);
- a **start-up hook** so everything returns after a reboot.

```bash
sh "$PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy/infra/android/bootstrap.sh"
```

**What you should see:** a series of headings (`== runit services`, `== boot hook`, `== commands`,
…) ending in `== done`, and a block listing a schedule (the *crontab*). A warning saying to fill in
`android.env` is expected; Part 13 does it.

Give the new commands a moment, then check:
```bash
. ~/.profile
sleep 10
sv status postgres bot crond sshd
```
**What you should see:** four lines starting with `run:` — one each for `postgres`, `bot`,
`crond`, `sshd`.

If `bot` says `down:` instead, the bot has not been started yet (for example because the token was
empty when bootstrap ran). Start it:
```bash
sv up bot
```

Watch the bot's own log to see it come alive (press <kbd>Ctrl</kbd>+<kbd>C</kbd> to stop watching):
```bash
tail -f ~/logs/bot/current
```
**What you should see:** a line like `polling as @homebuddy_ayu_bot (8123456789)`. That means the bot
has connected to Telegram and is waiting for messages.

### 11.1 Turn the SSH password off

Now that you can log in with a key (Part 7.4), disable the guessable password:
```bash
echo 'PasswordAuthentication no' >> "$PREFIX/etc/ssh/sshd_config"
sv restart sshd
```
Open a **new** computer terminal and make sure `ssh -p 8022 <USER>@<IP>` still works (it will, using
your key) before you close the current one.

### 11.2 Keep the computer-side shortcut

To avoid retyping the long command, on the **computer** add this to `~/.ssh/config`
(create the file if it does not exist):
```
Host hb-phone
    HostName <YOUR_PHONE_IP>
    Port 8022
    User <YOUR_TERMUX_USERNAME>
```
After that, `ssh hb-phone` is all you type.

### 11.3 Add your AI key (optional)

🔗 *Skip this if you did not get a key in Part 2.* Use the name from the Part 2 table, for example:
```bash
hb-set-ai-key deepseek
```
It asks you to paste the key (you will not see it as you paste — that is on purpose), then:
1. **checks the key with the AI service** — a wrong or expired key is refused and nothing is saved;
2. saves it in the bot's private settings file (`.env`);
3. restarts the bot and tells you whether AI is now on.

**What you should see:** `Key accepted by deepseek.`, `Saved DEEPSEEK_API_KEY.`, `Restarting the
bot…`, `Bot is healthy and AI is on.`

Other uses, any time later:
```bash
hb-set-ai-key                      # which services have a key (shows only the last 4 characters)
hb-set-ai-key deepseek             # replace the key, e.g. after you renewed it
hb-set-ai-key deepseek --remove    # take it out; the bot goes back to manual entry
```

**Using a third-party AI service?** Some providers (often called "gateways" or "agents") give you
their own **base URL** and **model name** instead of an official DeepSeek/Gemini/OpenAI account.
Use the `openai` slot — it has the right capabilities (text and pictures) and is the most
compatible — and add the address and model:
```bash
hb-set-ai-key openai --base-url https://their-host.example/v1 --model their-model-name
```
It asks for the key as usual, then **checks the key against that address and model** (a wrong key
is refused and nothing is saved). Behind the scenes it stores two extra settings in the bot's
`.env`, `AI_BASE_URL_OVERRIDES` and `AI_MODEL_OVERRIDES`, which the bot already understands. The
address should be the one to which your provider's own `/models` path can be added
(`…/v1` → `…/v1/models`). Run `hb-set-ai-key` afterwards: the listing shows the custom address and
model. If the service says the model is not in its list, it is only a warning; the bot may still
work with it. To change the address or model later, run the command again with new values.
You can add keys for **several** services: the bot uses the first one in its preferred order and
falls back to the others if that one fails.

---

## Part 12 — Try it out

📱 **In Telegram.** *(Not yet tested on a phone with a live token — tell us if it differs.)*

1. Open your bot (search its username) and send `/start`.
2. It asks for a **household name**, for example `Rumah Ayu`. You become the **owner**.
3. Record something. Send a sentence:
   ```
   makan siang 45rb di sate taichan
   ```
   The bot replies with a **draft** and buttons: **Simpan** (save), **Ubah** (edit), **Buang** (discard).
   Tap **Simpan**. *Nothing is saved until you tap.*
4. Record a whole day at once — start with a date, then one expense per line:
   ```
   26 Oktober
   Bubur 16rb
   Bensin 200rb
   Ramen hakata 159rb
   ```
   Tap **Simpan semua**.
5. Send `/laporan` for the month's summary with a chart, and `/export` for a spreadsheet (CSV) file.
6. To add a family member: send `/invite`; the bot gives a **6-digit code** (valid 24 hours, one
   use). They open the bot and send `/join 482913`.
7. If you added an AI key: send a **photo** of a receipt (as a *photo*, not as a *file*).

8. **Fix a saved entry by replying to it.** Reply to the bot's "saved" message with what was
   wrong: `salah, 54rb` (amount), `kategori transport`, `kemarin` or `tgl 25` (date), `di indomaret`
   (shop), `catatan: untuk arisan` (note; `catatan -` empties it), `akun bca` (which account
   it was paid from), or `hapus` (remove). The bot replies with what changed. The same fields are
   in the **Ubah** menu under `/riwayat`.

### Using it in a family group

The bot can live in a family group chat. Three quick steps once:

1. In **@BotFather**, send `/setprivacy`, choose your bot, tap **Disable**. *(Bots start with
   "privacy on", which hides ordinary group messages from them.)*
2. **Remove the bot from the group and add it again** (Telegram applies the change only on re-join).
3. In the group, **you (the owner)** send `/hubungkan`. The bot confirms the group is linked.
   `/lepas` undoes it.

In the group, the bot is deliberately quiet. It only reads:

- messages that start with **`catat` and have an amount**: `catat makan siang 45rb`. Without
  `catat`, or without an amount, it says nothing (except a short hint if you typed `catat` alone).
  A whole day still works: `catat 26 Oktober` then one expense per line.
- **photos whose caption starts with `catat`** (a family photo is never sent to the AI).
- **replies to its own messages**: reply `salah, 54rb` to a saved entry to fix it.

Its replies thread under your message, so everyone can see whose entry it is. Only household
members get answers; guests are ignored. The monthly report, bill reminders, weekly summary and
evening nudge arrive **in the group** once it is linked.

### More commands worth knowing

- **`/belanja telur, susu 2`** — a shared shopping list. Tap **✅ Beli** on an item to type its price
  later (`30rb`, or `2x15rb`), or reply to the list message with `telur 30rb, susu 36rb`. Tap
  **🧾 Selesai** and the bought items become **one transaction**; items you didn't buy can be moved
  to the next list.
- **`/tagihan`** — repeating bills. Add one with `/tagihan tambah listrik 450rb tgl 20`. The bot
  reminds the group the day before and on the due date (08:00); tap **✅ Sudah dibayar** to record
  it, or **✏️ Nominal lain** if the amount was different.
- **`/laporan makan`** — one category's own report for the month: total, its share, how it changed
  from last month, the top stores or items, the biggest entries, and a bar chart. Under a normal
  `/laporan` there is a button for every category, so you can just tap. Add a month if you like:
  `/laporan oktober makan`.
- **`/cari bensin`** — search your history. You can add a size (`>500rb`, `<50rb`) and a month
  (`/cari oktober makan`).
- **`/tahunan 2026`** — a year in review with a chart of spending per month. Also sent
  automatically every 1 January.
- **`/pengingat mati`** — switch off the 20:00 reminder for days with no entries (`nyala` turns it
  back on).
- A **weekly summary** arrives every Monday morning: last week's total, top categories, each
  member's share, budgets above 80%, and a warning when a category jumped far above its usual
  amount.

The full command list: send `/help`. Full explanations: [`docs/setup-telegram.md`](setup-telegram.md).

**Final test — does it survive trouble?**
- 🔗 `pkill -f finance-bot` *(Linux's way to force-quit it)* — within a few seconds the bot should
  answer again, because the supervisor restarts it.
- 📱 Swipe Termux away from the recent-apps screen — the bot keeps answering.
- 📱 Lock the screen and wait an hour — the bot keeps answering.

---

## Part 13 — Alerts and backups

**What happens when something breaks?** Two things protect you. **Alerts** tell you quickly that
something is wrong. **Backups** make sure you can recover. Both work through the Telegram bot you
already have, with no extra account. Set up the backup (13.2) before you rely on the bot: until
then the phone holds the only copy of your data.

### 13.1 Alerts — the phone messages you on Telegram

The bot you already created can also send *you* messages. Nothing to sign up for: it uses the bot's
token and your Telegram number (the `TELEGRAM_ADMIN_IDS` from Part 10). *This part was tested on a
real phone, including each alert below.*

> **One requirement:** you must have opened your bot in Telegram and pressed **Start** at least
> once. Telegram does not let a bot message someone who has never talked to it.

**You get a message when:**

| Situation | Message starts with |
| --- | --- |
| The bot stopped answering for 6 minutes (it is restarted automatically) | 🔴 |
| You stopped the bot on purpose (`sv down bot`) and left it stopped | 🔴 |
| The bot crashed and restarted by itself | 🔄 |
| The battery is hotter than 45 °C | 🔴 |
| The phone is unplugged from the charger | 🔴 |
| Phone storage is almost full (under 2 GB) | 🔴 |
| The phone restarted | 📱 |
| A problem ends | ✅ (says how long it lasted) |

To avoid pestering you, each problem produces **one** message when it starts, a **reminder every 6
hours** while it lasts, and **one** message when it is fixed. If Telegram cannot be reached at that
moment, it tries again two minutes later instead of forgetting.

**A daily summary at 08:00** (delivered without a sound): bot health and uptime, restarts, how many
expenses were recorded, the month so far, battery, storage and whether backups exist. It has a
second purpose: *if the phone dies or loses the internet, it cannot warn you, because the alerts
come from the phone itself.* So **if the morning summary does not arrive by about 08:30, go and
look at the phone.** It is the free substitute for an outside watchman.

**Try it** (🔗 on the phone, through the computer). This sends you real messages:
```bash
hb-notify "Test: if you can read this, alerts work"
hb-digest
```
Both should arrive within seconds. `hb-digest --print` shows the summary on screen instead.

**Quiet mode while you work.** To stop alerts while you do maintenance:
```bash
touch ~/.cache/home-buddy/maintenance      # silence everything
rm ~/.cache/home-buddy/maintenance         # back to normal
```
(The daily summary tells you if you forgot to turn it off.)

**Change the limits** in `~/.config/home-buddy/android.env`: `MAX_TEMP_C` (45), `MIN_FREE_MB`
(2048), `FAIL_THRESHOLD` (3 checks, 2 minutes apart), `REMIND_HOURS` (6),
`BACKUP_MIN_INTERVAL_HOURS` (336 = 14 days between scheduled backups) and `BACKUP_MAX_AGE_HOURS`
(360 = warn after 15 days without one).

**For the battery and temperature alerts**, the **Termux:API** app from Part 4 must be installed
and opened once. Without it, those two alerts are silently skipped; everything else still works.

**A second channel (optional): ntfy.** If you also want alerts on an app that does not depend on
Telegram, install the free **ntfy** app (<https://ntfy.sh>), subscribe to a **long, random topic
name** that nobody could guess (anyone who knows the name can read your alerts), and put the same
name in `android.env` as `NTFY_TOPIC=your-long-random-name`.

### 13.2 Backups — an encrypted copy in your Telegram chat every two weeks

**What it does.** Every 14 days at 02:30 the phone copies the database, **locks the copy with a
code only you hold**, and sends the locked file to you in Telegram as a document, silently. If the
phone is lost or breaks, the latest file is in your chat, and your expenses can be restored from it.
Telegram keeps the files, and a file is tiny (about 40 KB today). The phone actually checks every
night at 02:30 and only makes a backup when 14 days have passed since the last one, so a night the
phone was off is caught up the next night. Want one right now? Run `hb-backup` yourself — a manual
run always goes.

**Why locked?** The file holds your family's finances, and a chat is not a vault. It is locked with
a tool called **age**, using a **pair of keys**:
- the **public key** can only *lock*. It is safe to put on the phone and even to show people;
- the **private key** can *unlock*. It stays **with you and never touches the phone**.

So neither a stolen phone nor someone reading your chat can open a backup. Only you can.

> **If you lose the private key, every backup becomes unreadable, for everyone, forever.** Keep two
> copies: one in your password manager and one printed or on a USB stick somewhere safe.

**Step 1 — make your key pair** (🖥️ on the computer, not the phone):
```bash
brew install age                 # Mac. On Linux/WSL: sudo apt install age
age-keygen -o hb-backup-key.txt
```
It prints a line like `Public key: age1…`. That line is the public key. (Newer versions make a very
long one, a couple of thousand characters. That is normal.) The file `hb-backup-key.txt` holds the
private key: **move it into your password manager now** and then delete it from the computer.

**Step 2 — tell the phone the public key** (🔗 on the phone, through the computer). Paste only the
part that starts with `age1`:
```bash
hb-set-backup-key age1...your-public-key...
```
It refuses a private key if you paste one by mistake (the one starting `AGE-SECRET-KEY`).

**Step 3 — try it now instead of waiting for the next scheduled one:**
```bash
hb-backup
```
**What you should see:** `telegram: delivered`, and a file named `homebuddy-….dump.age` arrives in your
chat with the bot, with a caption saying it is encrypted. The first line of the next 08:00 summary
will then say `Backups (Telegram): last OK …`.

**Step 4 — practise a restore.** *A backup you have never restored is only a hope.* Download the file
from Telegram to your computer, then:
```bash
age -d -i hb-backup-key.txt homebuddy-….dump.age > homebuddy.dump     # unlock it with the private key
scp -P 8022 homebuddy.dump <YOUR_TERMUX_USERNAME>@<YOUR_PHONE_IP>:~/
ssh hb-phone 'bash -lc "hb-restore-drill ~/homebuddy.dump"'
```
The drill restores the file into a throwaway database (never the real one), lists every table with
its number of rows in the backup and in the live database, and ends with `RESULT: OK`. A few rows
that differ are normal if you recorded something after the backup was taken. Then delete the
unlocked copy: `rm homebuddy.dump` on the computer, and `rm ~/homebuddy.dump` on the phone.

**If a backup fails or stops arriving**, you get a 🔴 message. The phone also warns you if no backup has
succeeded for 15 days — the bi-weekly interval plus a day of grace — which catches the case where
the job never ran at all. A manual `hb-backup` runs immediately whenever you want one.

**A second copy, somewhere else (optional).** For two independent copies you can *also* use a
storage service such as Backblaze B2 or Cloudflare R2 (both have free tiers) through a tool called
**restic**. Put `RESTIC_REPOSITORY`, `RESTIC_PASSWORD` and the service's keys in
`~/.config/home-buddy/android.env` (the file explains each), run `restic init` once, and `hb-backup`
then uses both. Skip this if the Telegram copy is enough for you.

### Restoring after a disaster

Use this when the phone is lost or broken and you are setting up a new one.

1. Set up the new phone through **Part 11** (database, bot software, `.env`, services). When you
   reach Part 10.1, you can skip the *seed* step; the backup contains everything.
2. 🖥️ From your Telegram chat, download the **newest** `….dump.age` file to your computer and
   unlock it with your private key (kept in your password manager):
   ```bash
   age -d -i hb-backup-key.txt homebuddy-….dump.age > homebuddy.dump
   scp -P 8022 homebuddy.dump <YOUR_TERMUX_USERNAME>@<YOUR_PHONE_IP>:~/
   ```
3. 🔗 On the phone, stop the bot, load the backup into the database, and start the bot again:
   ```bash
   sv down bot
   PGPASSWORD=$(cat ~/.config/home-buddy/pg-password) pg_restore --clean --if-exists --no-owner \
       --single-transaction --exit-on-error -h 127.0.0.1 -U homebuddy -d homebuddy ~/homebuddy.dump
   sv up bot
   rm ~/homebuddy.dump
   ```
   `--single-transaction` means it is all-or-nothing: if anything goes wrong, nothing changes.
4. In Telegram send `/laporan` and check the totals look right. Then run `hb-backup` once so the new
   phone makes its own first backup.

> **Same bot or a new one.** The people and the household in a backup are tied to Telegram user
> numbers, not to the bot, so a new bot (a new token in `.env`) should work too. Everyone just chats
> with the new bot instead.

---

## Part 14 — Everyday use

🖥️ Log in with `ssh hb-phone` (Part 11.2). Then:

| I want to… | Type |
| --- | --- |
| See if everything is running | `sv status postgres bot crond sshd` |
| Read what the bot is doing | `tail -f ~/logs/bot/current` (Ctrl+C to stop) |
| Restart the bot | `sv restart bot` |
| Stop the bot on purpose | `sv down bot` *(the watchdog will not restart it)* |
| Start it again | `sv up bot` |
| Back up right now | `hb-backup` *(a file arrives in your Telegram chat)* |
| Check a backup really restores | `hb-restore-drill <file>` *(Part 13.2)* |
| Change the backup key | `hb-set-backup-key age1…` *(`--remove` turns it off)* |
| Update to the newest version | `home-buddy-deploy origin/main` *(backs up first, updates, and rolls the program back if the new version does not start)* |
| See watchdog warnings | `cat ~/logs/watchdog.log` *(empty = no problems)* |
| Add or change the AI key | `hb-set-ai-key deepseek` *(Part 11.3)* |
| Silence alerts while I work | `touch ~/.cache/home-buddy/maintenance` *(delete the file to turn them back on)* |
| Send myself a test alert / the summary | `hb-notify "test"` / `hb-digest` |
| Update the phone's software safely | `hb-update-termux` *(once a month is plenty; see below)* |

> **Updating** replaces the program, not your data. It cannot undo a change to the database layout
> if one has run — in that case restore from the backup it just took.

**After a power cut or restart:** unlock the phone's screen once. Within about a minute the bot is
back, and you get a "the phone restarted" message. If the 08:00 summary does not arrive, the phone
is offline.

**Remote access after a restart:** the remote login (`sshd`) only starts once the Tailscale
connection on the phone is up, which can take a minute or two. `ssh hb-phone` keeps saying
"connection refused" until then. The bot does not wait for this.

**After every Android update:** run `./infra/android/harden.sh` from the computer again, and check
the Part 3.3 background settings are still off.

**Keeping the phone's software up to date.** Termux (the app that provides the terminal) has its own
programs that should be updated once in a while. **Do not type `pkg upgrade` yourself**: updating
under a running bot and database can break them (an update once left the remote login unable to start).
Use the helper instead — it pauses alerts, takes a fresh backup (and stops if that fails), stops the
bot and the database, updates, starts them again, checks the bot is healthy, and tells you the result:
```bash
hb-update-termux
```
It takes a few minutes and prints `== 1/6 …` to `== 6/6 …` as it goes. Your connection does not need
to stay up during the update; if it drops, the update continues on the phone.

**Log files don't grow forever.** The daily summary quietly trims the phone's log files
(`watchdog.log`, `digest.log`, `backup.log`) once they get large, keeping the newest part.

**Reaching the phone from outside your home (optional).** Install **Tailscale** (free) on the phone
and on your computer and sign in to the same account. It creates a private network between your
devices. Use the phone's Tailscale address (it starts with `100.`) instead of the Wi-Fi IP in
`ssh`. Nothing is exposed to the internet.

---

## When something goes wrong

| What you see | Most likely reason → what to do |
| --- | --- |
| `adb devices` shows nothing | Bad cable, or USB debugging is off. Try another cable; re-check Part 3.1; reconnect and tap **Allow**. |
| `adb devices` says `unauthorized` | Look at the phone screen and tap **Allow**. |
| `CANNOT LINK EXECUTABLE "sshd": library "libcrypto.so.4" not found` | You installed a package without upgrading first. In Termux run `pkg upgrade -y`, then try again. |
| `ssh: connect … Connection refused` / `timed out` | The phone's IP changed (Part 7.2), the phone is asleep or on another network, or `sshd` is not running: on the phone run `sv-enable sshd`. |
| `Permission denied (publickey)` | Your key is not on the phone yet. Redo Part 7.4, or temporarily re-enable the password. |
| `REMOTE HOST IDENTIFICATION HAS CHANGED` | You are connecting to a different device at the same address. If you really reinstalled Termux, remove the old line from `~/.ssh/known_hosts` (the message tells you which). |
| `sv: fail: … unable to change to service directory` | You ran it in a shell that has not loaded the helper settings. Run `. ~/.profile` first, or log in again. For one-line commands use `ssh hb-phone 'bash -lc "sv status bot"'`. |
| `bot` shows `down:` | It was never started, or you stopped it. `sv up bot`. If it was held back because the token was empty, fix `.env` (Part 10), run `sh $PREFIX/var/lib/proot-distro/containers/debian/rootfs/opt/home-buddy/infra/android/bootstrap.sh`, then `sv up bot`. |
| Bot log: `TELEGRAM_BOT_TOKEN is empty` | The token is missing in the `.env` file (Part 10). |
| Bot log: `Unauthorized` | The token is wrong or was revoked. Copy it again from BotFather. |
| Bot log or chat: `Conflict: terminated by other getUpdates request` | **Another copy of the same bot is running** (another computer, a server, a second phone). Stop it. |
| Bot silent in a **group** | Group chats need *privacy mode* off: BotFather → `/setprivacy` → your bot → **Disable**. See [`setup-telegram.md`](setup-telegram.md). |
| `TypeError: _eval_type() got an unexpected keyword argument 'prefer_fwd_module'` | `uv` installed a *pre-release* Python. Check `proot-distro login debian -- /opt/home-buddy/.venv/bin/python --version`: a version with `rc` in it is wrong. Reinstall `uv` without a version number (Part 9.2) and rebuild. |
| `database "homebuddy" does not exist` or login failures | Re-run Part 8's block (it is safe to repeat) and make sure the password in `.env` is the one in `~/.config/home-buddy/pg-password`. |
| Everything worked yesterday, now the bot is dead after a restart | Unlock the phone. If it still is not back, `ssh hb-phone`, run `sv status …`, and read `tail ~/logs/bot/current`. |
| Bot stops after some hours with the screen off | Android is freezing it. Redo Part 3.3 and Part 6; check Termux's battery setting is *Unrestricted*. |
| Phone is hot | Move it somewhere cooler; remove the case; you get an alert above 45 °C. If it stays hot, stop using it as a server. |
| `hb-set-ai-key` says the key was rejected (HTTP 401/403) | The key is wrong, expired, or the account has no credit. Copy it again from the service's dashboard. Nothing was changed. |
| "Aku belum kenal kamu" | You are not a member yet: send `/start` (new household) or `/join <code>`. |
| "Aku belum punya akses ke model AI" | No AI key set: `hb-set-ai-key <service>` (Part 11.3). Manual text entry still works. |

When asking for help, **never paste your token, API keys, or the contents of `.env`**.

---

## Moving existing data from another server (optional)

*(Not yet tested on a phone.)* If the bot already runs elsewhere and you want to **move its data**
to the phone:

1. **Do not run both bots at once** (they would fight over the token). Stop the old bot first.
2. On the **old server**, take a copy of the database (a *dump*):
   ```bash
   docker compose exec -T postgres pg_dump -U <DB_USER> -Fc <DB_NAME> > homebuddy.dump
   ```
3. Copy `homebuddy.dump` to the phone:
   ```bash
   scp -P 8022 homebuddy.dump <YOUR_TERMUX_USERNAME>@<YOUR_PHONE_IP>:~/
   ```
4. 🔗 On the phone, stop the bot, load the dump into the **empty** database (do this *instead of*
   the `seed` step in Part 10.1, or on a database that is freshly created):
   ```bash
   sv down bot
   pg_restore --no-owner --role=homebuddy -h 127.0.0.1 -U homebuddy -d homebuddy ~/homebuddy.dump
   sv up bot
   ```
   (You will be asked for the password: it is in `~/.config/home-buddy/pg-password`.) Restoring an
   *older* PostgreSQL's dump into a *newer* one — as here — is supported.
5. In Telegram, send `/laporan` and check your numbers match before you delete anything on the old server.

---

## Glossary — what the words mean

| Word | Plain-English meaning |
| --- | --- |
| **adb** | *Android Debug Bridge*. A computer program that sends instructions to a phone over a USB cable. |
| **age / encryption** | A tool that locks a file so only the holder of the matching key can open it. *Encryption* is that locking. |
| **AI model / provider** | A program that "understands" text and images, run as a paid online service by a company (the *provider*). |
| **API / API key** | The way one program talks to another. An *API key* is the secret password that proves you may use a service. |
| **APK** | The file format of an installable Android app. |
| **Backup** | A copy of your data, kept somewhere else so a failure does not destroy the only copy. |
| **Bot** | A program that has a Telegram account and answers messages automatically. |
| **BotFather** | Telegram's own official bot for creating and managing bots. |
| **Clone** | Download a full copy of a code repository. |
| **Cron / crontab** | A scheduler: "run this every day at 02:30". The *crontab* is its to-do list. |
| **Daemon** | A program that runs quietly in the background, waiting for work. |
| **Database** | An organised store of information (here, every expense) that programs can search quickly. |
| **Debian** | A popular, stable version of Linux. |
| **Dead-man's switch** | An alarm that goes off when a regular signal *stops* — used to detect that something died silently. The 08:00 summary is a simple version: you notice when it *stops* arriving. |
| **Developer options** | A hidden Android settings menu with advanced switches. |
| **Doze** | Android's deep-sleep mode that freezes background apps to save battery. |
| **F-Droid** | An app store for free, open-source Android apps. |
| **Git / repository** | A tool and a folder that store code together with its full history. |
| **Health check** | A quick "are you alive and working?" question a program asks another. |
| **IP address** | A device's address on a network, like `192.168.1.23`. |
| **Library** | Ready-made code that a program uses instead of writing everything itself. |
| **Linux** | A free operating system family; most of the world's servers run it. |
| **Log** | A running diary a program writes about what it does — the first place to look when something is wrong. |
| **Long polling** | How this bot gets messages: it keeps asking Telegram "anything new?" so you never open your router to the internet. |
| **Migration** | A step that builds or changes the database's tables. |
| **Package** | One installable program or library (`pkg install` installs packages). |
| **Postgres / PostgreSQL** | The free database program we use. |
| **proot** | A tool that lets a Linux system run inside Android's Termux without special permissions. |
| **Public key / private key** | A matched pair. The public key can only lock things and is safe to share; the private key unlocks them and must stay secret. |
| **Python** | The programming language the bot is written in. |
| **Rooting** | Unlocking an Android phone's deepest controls. Risky; **not** needed here. |
| **runit / service** | The supervisor that starts programs, restarts them if they crash, and starts them at boot. Each supervised program is a *service*. |
| **Seed** | Fill a new database with its starting data (here, expense categories). |
| **Server / VPS** | A computer that runs programs for you around the clock. A *VPS* is a rented one. |
| **SSH / SSH key** | An encrypted remote control for another computer's terminal. A *key* is a long secret file used to log in instead of a password. |
| **Tailscale** | A free service that creates a private, encrypted network between your own devices. |
| **Telegram token** | The secret that proves you own a bot. Treat it like a password. |
| **Termux** | An Android app that provides a terminal and Linux tools on a phone. |
| **Terminal** | A window where you type commands instead of clicking. |
| **USB debugging** | An Android setting that lets a connected computer give the phone developer instructions. |
| **uv** | A tool that installs Python and a project's libraries at exactly the tested versions. |
| **Wake lock** | A request to the phone: "keep the processor awake, do not sleep." |
| **Watchdog** | A small program that checks another is alive and restarts it if not. |
| **WSL** | *Windows Subsystem for Linux*: a Linux terminal inside Windows. |
| **`.env` file** | A private text file of settings and secrets that a program reads on start-up. Never share or upload it. |
