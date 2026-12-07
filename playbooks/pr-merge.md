# Pull request and production workflow

CI is required before merging. Production builds are skipped on purpose when a documented gate applies; a skipped build is not a failure. Do not run an unapproved `deploy:` step. Back-port each live hot fix through a private pull request.
