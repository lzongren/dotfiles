#!/usr/bin/env bats

setup() {
  REPO="$(cd "$BATS_TEST_DIRNAME/.." && pwd)"
}

@test "the Ghostty theme and font in both READMEs match ghostty/config" {
  grep -q '^font-family = JetBrainsMonoNerdFont$' "$REPO/ghostty/config"
  grep -q '^theme = light:Catppuccin Latte,dark:Catppuccin Mocha$' "$REPO/ghostty/config"
  for readme in "$REPO/README.md" "$REPO/ghostty/README.md"; do
    grep -q 'JetBrains Mono Nerd Font' "$readme"
    grep -q 'Catppuccin' "$readme"
    ! grep -q 'Tomorrow Night Bright' "$readme" || false
    ! grep -q 'Hack Nerd Font' "$readme" || false
  done
}
