(() => {
  // Theme toggle
  const themeBtn = document.getElementById('theme-toggle');
  const syncTheme = () => {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    if (themeBtn) themeBtn.textContent = isDark ? '宣纸' : '夜间';
  };
  syncTheme();
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      document.documentElement.setAttribute('data-theme', next);
      try { localStorage.setItem('maam-theme', next); } catch {}
      syncTheme();
    });
  }

  // Citation tabs
  const citations = {
    bibtex: `@software{idleness2026maam,
  author  = {Idleness},
  title   = {{MAAM}: Mathematical-interest metrics calculator},
  version = {0.2.0},
  year    = {2026},
  url     = {https://github.com/Love-in-idleness/MAAM},
  license = {MIT}
}

@misc{aksenov2026compression,
  title         = {Compression is all you need: Modeling Mathematics},
  author        = {Vitaly Aksenov and Eve Bodnia and Michael H. Freedman and Michael Mulligan},
  year          = {2026},
  eprint        = {2603.20396},
  archivePrefix = {arXiv}
}

@misc{barkeshli2026ai,
  title         = {Artificial Intelligence and the Structure of Mathematics},
  author        = {Maissam Barkeshli and Michael R. Douglas and Michael H. Freedman},
  year          = {2026},
  eprint        = {2604.06107},
  archivePrefix = {arXiv}
}`,
    cff: `cff-version: 1.2.0
message: "Please cite the two source papers as well as this implementation."
title: "MAAM: Mathematical-interest metrics calculator"
version: 0.2.0
date-released: 2026-12-16
type: software
license: MIT
authors:
  - name: "Idleness"
references:
  - type: preprint
    title: "Compression is all you need: Modeling Mathematics"
    authors:
      - family-names: Aksenov
        given-names: Vitaly
      - family-names: Bodnia
        given-names: Eve
      - family-names: Freedman
        given-names: Michael H.
      - family-names: Mulligan
        given-names: Michael
    year: 2026
    doi: "10.48550/arXiv.2603.20396"
  - type: preprint
    title: "Artificial Intelligence and the Structure of Mathematics"
    authors:
      - family-names: Barkeshli
        given-names: Maissam
      - family-names: Douglas
        given-names: Michael R.
      - family-names: Freedman
        given-names: Michael H.
    year: 2026
    doi: "10.48550/arXiv.2604.06107"`,
  };

  const citeCode = document.getElementById('cite-code');
  const cTabs = Array.from(document.querySelectorAll('.c-tab'));
  cTabs.forEach((tab) => {
    tab.addEventListener('click', () => {
      cTabs.forEach((t) => {
        const selected = t === tab;
        t.classList.toggle('active', selected);
        t.setAttribute('aria-selected', selected ? 'true' : 'false');
      });
      const key = tab.getAttribute('data-cite') || 'bibtex';
      if (citeCode) citeCode.textContent = citations[key] || citations.bibtex;
    });
  });

  const fallbackCopy = (text) => {
    const area = document.createElement('textarea');
    area.value = text;
    area.setAttribute('readonly', '');
    area.style.position = 'fixed';
    area.style.opacity = '0';
    document.body.appendChild(area);
    area.select();
    try {
      return document.execCommand('copy');
    } finally {
      document.body.removeChild(area);
    }
  };

  // Copy buttons
  document.querySelectorAll('[data-copy-target]').forEach((btn) => {
    const orig = btn.textContent;
    let timer = null;
    btn.addEventListener('click', async () => {
      const targetId = btn.getAttribute('data-copy-target');
      const el = targetId ? document.getElementById(targetId) : null;
      if (!el) return;
      const text = el.textContent || '';
      if (timer !== null) clearTimeout(timer);
      let copied = false;
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(text);
          copied = true;
        } else {
          copied = fallbackCopy(text);
        }
      } catch {
        try {
          copied = fallbackCopy(text);
        } catch {
          copied = false;
        }
      }
      btn.textContent = copied ? '已复制 ✓' : '请手动复制';
      timer = setTimeout(() => {
        btn.textContent = orig;
        timer = null;
      }, 1600);
    });
  });
})();
