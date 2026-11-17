# Security policy

adb-door opens a privileged path into an Android app, so security reports are
welcome.

To report a vulnerability, use GitHub's private vulnerability reporting on this
repository ("Security" tab, "Report a vulnerability"). Please do not open a
public issue for it. You will get an answer as soon as the maintainer can; this
is a small project and there is no guaranteed response time.

Things that count as vulnerabilities: a way to reach the door without `adb`, a
way to put data from a request onto a command line, or a way to make the server
call something other than the tools the app declared.

The threat model is in the README, section "Security".
