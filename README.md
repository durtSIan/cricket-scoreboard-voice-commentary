# Cricket Scoreboard & Voice Commentary

A live cricket scoreboard and accessibility-focused voice commentary system for PlayHQ scoring sessions.

The desktop application reads an authenticated PlayHQ scorer session from a local Chrome DevTools connection, preserves a conventional match-summary display, detects cricket events, and publishes a responsive local-network scoreboard for phones and televisions. Commentary can be spoken on Windows or independently by connected phones.

## Why It Exists

Community cricket scoring is highly visual. Spectators who cannot continually watch the screen can miss runs, wickets, bowling changes, breaks, and match context. This project turns scorer-session changes into short spoken updates and makes the same live state available to phones around the ground over local Wi-Fi.

## Highlights

- Live PlayHQ scorer-session extraction through Chrome DevTools
- Desktop Tkinter match summary and commentary debug panel
- Responsive phone and TV scoreboard at `/tv`
- Browser speech on each connected phone
- Windows `System.Speech` commentary through PowerShell
- Event detection for runs, extras, wickets, over completion, innings changes, game result, toss, breaks, maidens, bowling changes, partnerships, and run-rate updates
- Editable commentary response variants
- Viewer count and scrolling event log
- English commentary with optional Hindi phone commentary

## Build Week And Codex

This project began as a working PlayHQ match-summary and Chrome extraction prototype before OpenAI Build Week. The pre-existing baseline could display live match information and had early commentary experiments.

During the Build Week submission period, I used Codex to meaningfully extend and prepare the project by:

- Reworking the phone scoreboard into a responsive single-column layout that fits narrow devices
- Improving compact bowler presentation so names and `O-M-R-W` figures remain readable on one line
- Preserving independent browser speech controls for each connected phone
- Hardening the public release by removing embedded PlayHQ identifiers and moving configuration to environment variables or manual entry
- Separating the competition repository from development backups, browser profiles, logs, and scorer-session artifacts
- Producing installation, architecture, privacy, local-network, and judging documentation
- Compiling and repeatedly validating the application after each change

### How Codex Helped

Codex acted as a pair programmer throughout an iterative, match-driven workflow. I supplied live scoring observations, screenshots, expected cricket terminology, and event logs. Codex traced the relevant state and rendering paths, proposed focused changes, edited the Python/HTML/CSS/JavaScript implementation, restarted the application, and checked for syntax or runtime failures.

Codex accelerated:

- Diagnosis of timing and state-deduplication problems from commentary logs
- Translation of scorer-screen transitions into deterministic event rules
- Responsive phone layout work embedded inside the Python HTTP server
- Safe repository preparation and credential review
- Documentation of a complex Windows, Chrome, PlayHQ, and local-Wi-Fi workflow

### Human Product And Engineering Decisions

I retained control of the cricket behavior and final wording. Key decisions I made included:

- Commentary should be short enough to remain useful during rapid scoring
- The scorer's existing display must continue working while voice is added
- Phones should synthesize speech locally rather than stream PC audio
- End-of-over commentary should follow authoritative scorer screens rather than unreliable score inference
- Bowler changes, wickets, maidens, partnerships, breaks, innings changes, and results require separate state and deduplication rules
- The public repository must not contain scorer credentials, browser profiles, or match logs

The primary evidence of this collaboration is the timestamped Codex build task supplied with the Devpost submission, together with the Build Week commit history and this change record.

## Requirements

- Windows 10 or 11 for desktop `System.Speech`
- Python 3.10 or newer
- Google Chrome
- A valid PlayHQ scorer login and access to the target match
- Phones or TVs connected to the same local network for remote viewing

The scoreboard and browser voice page can be adapted for other platforms. Windows desktop speech specifically uses `System.Speech`.

## Installation

```powershell
git clone https://github.com/durtSIan/cricket-scoreboard-voice-commentary.git
cd cricket-scoreboard-voice-commentary
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Start Chrome Debug Mode

Close existing Chrome windows, then launch a dedicated scorer session:

```powershell
$chrome = "C:\Program Files\Google\Chrome\Application\chrome.exe"
$arguments = @(
  "--remote-debugging-port=9222"
  "--user-data-dir=C:\PlayHQChromeDebug"
  "--incognito"
  "https://ca.score.playhq.com/"
)
Start-Process -FilePath $chrome -ArgumentList $arguments
```

Sign in to PlayHQ and open the required scoring session in that Chrome window.

## Run

```powershell
python app.py
```

Enter the PlayHQ API key and organisation ID in the desktop form, or provide them as environment variables:

```powershell
$env:PLAYHQ_API_KEY = "your-api-key"
$env:PLAYHQ_TENANT = "ca"
$env:PLAYHQ_ORGANISATION_ID = "your-organisation-id"
python app.py
```

Do not commit real credentials.

## Demonstration And Judging

The public demonstration video is provided in the Devpost submission. A direct YouTube link will also be added here once the final video is published.

Judges are not expected to reproduce a live match environment. Full live operation requires:

- An authorised PlayHQ scorer account
- Permission to access an actively scored match
- Organisation-specific PlayHQ configuration
- A dedicated local Chrome debugging session
- Phones or televisions connected to the same local network

Those third-party credentials and live-match permissions cannot be distributed with this repository. The video demonstrates the working scorer extraction, desktop debug panel, responsive phone scoreboard, and phone-generated commentary.

## Phone And TV Access

The application starts a local HTTP server on port `8080`. Open the URL shown beside **TV URL** on another device connected to the same network:

```text
http://YOUR-PC-IP:8080/tv
```

Tap **Enable Phone Voice** once on each phone. Browser security requires this user interaction before speech can begin.

## Commentary Debug Panel

The desktop panel shows:

- Latest event type and commentary line
- Detection and spoken timestamps
- Source mode
- Scrolling commentary and extraction debug log
- Voice enable, test phrase, and clear-log controls
- Editable commentary response variants

## Architecture

1. Tkinter hosts the desktop match summary and configuration.
2. Playwright connects to Chrome on `127.0.0.1:9222`.
3. The scorer-session DOM and event feed are normalized into match state.
4. Stateful event logic deduplicates and classifies commentary events.
5. A threaded local HTTP server publishes JSON state and the responsive `/tv` page.
6. Windows or browser speech synthesis speaks the resulting short commentary.

## Privacy And Security

- The application connects only to the local Chrome debugging endpoint unless fetching PlayHQ data.
- Chrome debugging exposes the dedicated browser session to local software. Use a separate Chrome profile and close it after scoring.
- Never commit API keys, client secrets, browser profiles, logs, or scorer-session data.

## Third-Party Notice

PlayHQ is a third-party scoring platform. This is an independent prototype and is not affiliated with, endorsed by, or sponsored by PlayHQ. Users are responsible for ensuring that they are authorised to access scorer sessions and use any third-party data or services involved.

## Competition

Prepared as a Cricket Scoreboard & Voice Commentary entry for OpenAI Build Week in the **Apps for Your Life** track.

## License

MIT
