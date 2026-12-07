# SSH Proxy Bridge: Bash prompt & non-interactive SSH integration, sourced by ~/.bashrc.
# spb-hook-version: 2
# No network requests are made and no output is printed to stdout/stderr.
_spb_vars='http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY no_proxy NO_PROXY'

_spb_restore() {
    local _spb_n _spb_current _spb_expected _spb_had
    if [ "${_spb_applied-}" = 1 ]; then
        for _spb_n in $_spb_vars; do
            eval '_spb_current=${'"$_spb_n"'-}'
            eval '_spb_expected=${_spb_set_'"$_spb_n"'-}'
            # Preserve manual changes made after the tool applied its values.
            if [ "$_spb_current" = "$_spb_expected" ]; then
                eval '_spb_had=${_spb_had_'"$_spb_n"'-}'
                if [ "$_spb_had" = x ]; then
                    eval 'export '"$_spb_n"'="${_spb_saved_'"$_spb_n"'}"'
                else
                    unset "$_spb_n"
                fi
            fi
        done
        unset _spb_applied _spb_active_port _spb_active_rules
    fi
    return 0
}

_spb_sync() {
    local _spb_owner _spb_port _spb_until _spb_now _spb_n _spb_url _spb_bypass _spb_rules
    if ! IFS=' ' read -r _spb_owner _spb_port _spb_until _spb_rules 2>/dev/null < "$HOME/.config/ssh-proxy-bridge/state"; then
        _spb_restore
        return 0
    fi
    case "$_spb_port:$_spb_until" in *[!0-9:]*|:*|*:) _spb_restore; return 0 ;; esac
    case "$_spb_rules" in *[!a-zA-Z0-9.,:-]*) _spb_restore; return 0 ;; esac
    _spb_now=$(command date +%s 2>/dev/null) || { _spb_restore; return 0; }
    if [ "$_spb_port" -lt 1024 ] || [ "$_spb_port" -gt 65535 ] || [ "$_spb_until" -le "$_spb_now" ]; then
        _spb_restore
        return 0
    fi
    if [ "${_spb_applied-}" = 1 ] && [ "${_spb_active_port-}" = "$_spb_port" ] &&
       [ "${_spb_active_rules-}" = "$_spb_rules" ]; then return 0; fi
    _spb_restore
    for _spb_n in $_spb_vars; do
        eval '_spb_had_'"$_spb_n"'=${'"$_spb_n"'+x}'
        eval '_spb_saved_'"$_spb_n"'=${'"$_spb_n"'-}'
    done
    _spb_url="http://127.0.0.1:$_spb_port"
    _spb_bypass="localhost,127.0.0.1,::1${_spb_rules:+,$_spb_rules}${_spb_saved_no_proxy:+,$_spb_saved_no_proxy}${_spb_saved_NO_PROXY:+,$_spb_saved_NO_PROXY}"
    for _spb_n in http_proxy https_proxy HTTP_PROXY HTTPS_PROXY all_proxy ALL_PROXY; do
        export "$_spb_n=$_spb_url"
        eval '_spb_set_'"$_spb_n"'=$_spb_url'
    done
    export no_proxy="$_spb_bypass"
    _spb_set_no_proxy=$_spb_bypass
    export NO_PROXY="$_spb_bypass"
    _spb_set_NO_PROXY=$_spb_bypass
    _spb_applied=1
    _spb_active_port=$_spb_port
    _spb_active_rules=$_spb_rules
    return 0
}

# Keep the previous command's exit status available to the user's prompt.
_spb_prompt() {
    local _spb_rc=$?
    _spb_sync
    return "$_spb_rc"
}

if [[ $- == *i* ]]; then
    if [[ $(declare -p PROMPT_COMMAND 2>/dev/null) == 'declare -a '* ]]; then
        _spb_found=0
        for _spb_cmd in "${PROMPT_COMMAND[@]}"; do
            [[ $_spb_cmd == _spb_prompt ]] && _spb_found=1
        done
        [[ $_spb_found == 1 ]] || PROMPT_COMMAND=(_spb_prompt "${PROMPT_COMMAND[@]}")
        unset _spb_found _spb_cmd
    else
        case ";${PROMPT_COMMAND-};" in
            *';_spb_prompt;'*) ;;
            *) PROMPT_COMMAND="_spb_prompt${PROMPT_COMMAND:+;$PROMPT_COMMAND}" ;;
        esac
    fi
fi
_spb_sync
