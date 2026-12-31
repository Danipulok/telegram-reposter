# Contributing

You need [`uv`](https://docs.astral.sh/uv/getting-started/installation/) and [`just`](https://just.systems/man/en/packages.html).

```sh
just install
just ci
```

`just schema` writes `schema/config.schema.json` again after a change to the config's keys; the tests fail while it is out of date.

`just bench` measures how long the reposter's own code takes over one new post, without the network. On every pull request [CodSpeed](https://codspeed.io) runs the same measurements and reports how much faster or slower it got.

`just links` checks every link in the Markdown files; it needs [`lychee`](https://github.com/lycheeverse/lychee#installation).

`just docs-serve` shows this site at `http://localhost:8000` and rebuilds it on every change; `just docs-build` builds it into `site/` and fails on a link to a page or a heading that does not exist.

`just docs-banner` draws `docs/assets/banner.png` and `docs/assets/logo.png` again from `scripts/banner/` after a change there; it needs Chrome (`CHROME` names another binary) and the network for the fonts.
