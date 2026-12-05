# Privacy

classroom-mcp is a program that runs on your computer. It is not a service, and its author never
receives anything from it.

**What it stores, and where.** Everything stays in one folder on your computer:
`~/.config/classroom-mcp/` (or `%LOCALAPPDATA%\classroom-mcp\` on Windows, or wherever
`CLASSROOM_MCP_HOME` points).

- `chrome-profile/`: the browser profile you signed in with. It holds your Google session cookies,
  encrypted by your operating system's keychain the same way Chrome protects them. Treat it like a
  password: don't share it or sync it.
- `cache/files/`: attachments you asked it to read.
- `cache/screenshots/`: screenshots of the *Your work* panel taken during `prepare_submission`.

`classroom-mcp logout` deletes all of it.

**Who it talks to.** Only Google, as you: `classroom.google.com`, `docs.google.com`,
`drive.google.com` / `drive.usercontent.google.com`, and the Google sign-in pages. There is no
telemetry, analytics, crash reporting, update check or any server run by this project.

**What your AI tool sees.** The tool results you ask for (course names, assignment text, file
contents and so on) go to whichever MCP client you connected, and from there to that client's AI
provider under that provider's own privacy terms. classroom-mcp doesn't control that part. Pick a
client you trust with your coursework.

**No Google Cloud project.** classroom-mcp doesn't use the Classroom API or an OAuth app, so no
developer (including the author) is ever granted access to your account.
