# Security

Report vulnerabilities privately through GitHub's "Report a vulnerability" (Security tab), not a public issue.

Areas that matter most: the Frigate writer (`raptor_vision.frigate`, which can change a live NVR config) and anything that sends
camera pictures to a model provider. The writer is read-only by default, refuses locked and foreign items, backs up first and
rolls back; a bypass of any of these is a vulnerability. Tokens are read from files and never logged.
