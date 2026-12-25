# Datasette on Fedora

Read [README.md](README.md) for the service and projection contracts and
[SECURITY.md](SECURITY.md) for the public source boundary. Use
[project-capsule.yaml](project-capsule.yaml) to select checks.

- Keep every route behind the Access gateway. Menu visibility is a display
  preference. SQL can read every served table.
- Use only temporary databases and the synthetic identity from `tests/sample.py`.
  Never read a live profile, refresh a producer or start the installed service for a test.
- Review new public files individually and update `tools/sources.txt` after review.
  Stage the intended paths and run `python3 -B tools/public_tree.py`.
- With the pinned requirements, run `python3 -B -m unittest discover -s tests -v`.
  Verify the Test and Security workflows on the published commit. The browser
  check uses sample data. The image build does not publish an image.
