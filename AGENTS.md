# Telemetry

- Keep the SDKs independent of PostHog. Capture API mapping belongs in the
  Collector exporter.
- Update `schema/event.schema.json` first when changing the event contract. Run
  `python3 schema/generate_sdk_rules.py` and update shared fixtures as needed.
- Review new telemetry fields against [the privacy policy](docs/privacy.md).
- Run `go test -race ./...` and `python3 tests/integration/collector_test.py`.
  The integration requirements are in `tests/requirements.txt`.
- Follow [CONTRIBUTING.md](CONTRIBUTING.md) when preparing a pull request.
