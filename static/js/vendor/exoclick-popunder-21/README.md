# ExoClick PopMagic v21 adapter

Based on the v21 publisher tag supplied for zone 6116456 and the matching
https://a.pemsrv.com/popunder1000.js source inspected on 2026-11-30.
Source SHA-256: `55269da7d256e91c427acca24f4494eff0553dfe177286e0ac0c0ed7fda76a5b`.

The provider's configuration, TCF/AGEGO integration, URL generation, cookie cap,
bot check and trigger filtering are retained. The unused navigation methods and
script inspection hooks are omitted. The initializer runs as a local ES module;
remote script loading is disabled and custom targeting stays module-local.
Provider requests and the ad destination use HTTPS even on an HTTP local site.

The desktop opening uses a single native `window.open` for the requested video.
Only after that succeeds does the existing tab navigate to the provider's ad URL.
If the browser refuses the new tab, the original link navigates normally and no
display event or cap is recorded. There are no synthetic modifier clicks or focus
workarounds. Actual tab focus remains under the browser's control.
