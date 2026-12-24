# Each documented way to install, each in its own HOME.
SYS=/usr/bin:/bin:/usr/sbin:/sbin
BREW=/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:$SYS
mkdir -p /tmp/log
c() { # label path script
  local h=/Users/runner/h/$1; mkdir -p "$h"
  ( cd "$h"; s=$SECONDS
    env -i HOME="$h" USER=runner PATH="$2" TERM=xterm-256color LANG=en_US.UTF-8 SHELL=/bin/zsh /bin/zsh -lc "$3" </dev/null
    echo "rc=$? $((SECONDS - s))s" ) > /tmp/log/$1.log 2>&1
}
AFTER='; echo "--- new terminal"; zsh -lic "which gptme; gptme --version" </dev/null'
brew install -q pipx uv >/tmp/log/00-brew.log 2>&1; tail -3 /tmp/log/00-brew.log
c 01-oneliner-clean-mac $SYS "which python3 pip3 uv pipx; curl -sSf https://gptme.ai/install.sh | sh -s -- --yes $AFTER" &
c 02-pip3-apple-python $SYS "python3 --version; pip3 install --user gptme $AFTER" &
c 03-pip-user-pipx-apple $SYS "pip3 install --user pipx; python3 -m pipx install gptme; python3 -m pipx ensurepath $AFTER" &
wait
c 04-brew-pipx $BREW "pipx install gptme; pipx ensurepath $AFTER" &
c 05-brew-uv $BREW "uv tool install gptme; uv tool update-shell $AFTER" &
c 06-oneliner-brew $BREW "curl -sSf https://gptme.ai/install.sh | sh -s -- --yes $AFTER" &
c 07-uv-apple-python $BREW "uv tool install --python /usr/bin/python3 gptme $AFTER" &
wait
c 08-uv-all-from-git $BREW "uv tool install 'git+https://github.com/gptme/gptme.git[all]' $AFTER" &
c 09-pr6895-clean-mac $SYS "curl -sSfL https://raw.githubusercontent.com/gptme/gptme/refs/pull/6895/head/scripts/install.sh | sh -s -- --yes $AFTER" &
c 10-pipx-all $BREW "pipx install 'gptme[all]' $AFTER; pipx uninstall gptme; ls -A" &
wait
for f in /tmp/log/*.log; do echo "=================== $f"; tail -c 5000 "$f"; done
