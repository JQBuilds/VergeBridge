use clash_verge_logging::{Type, logging};
use serde_yaml_ng::{Mapping, Value};
use std::collections::HashSet;

/// Port of the second VLESS+REALITY inbound that accepts muxed streams.
pub(super) const DEFAULT_MUX_PORT: u16 = 8443;
/// Default number of outer connections a mux client may open.
pub(super) const DEFAULT_MUX_MAX_CONNECTIONS: u8 = 8;
/// Default number of existing streams before a new outer connection is opened.
pub(super) const DEFAULT_MUX_MIN_STREAMS: u8 = 2;
const MAX_CONNECTIONS_RANGE: std::ops::RangeInclusive<i64> = 1..=32;
const MIN_STREAMS_RANGE: std::ops::RangeInclusive<i64> = 1..=64;
const MUX_SUFFIX: &str = "-MUX";

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) struct VlessMuxOptions {
    pub enabled: bool,
    pub port: u16,
    pub max_connections: u8,
    pub min_streams: u8,
}

impl VlessMuxOptions {
    pub(super) const fn new(enabled: bool, port: u16) -> Self {
        Self {
            enabled,
            port: if port == 0 { DEFAULT_MUX_PORT } else { port },
            max_connections: DEFAULT_MUX_MAX_CONNECTIONS,
            min_streams: DEFAULT_MUX_MIN_STREAMS,
        }
    }

    /// Applies optional `verge.yaml` overrides, validating each value.
    ///
    /// Invalid individual values fall back to their default; an inconsistent
    /// pair (`min_streams > max_connections`) falls back to the default pair.
    /// Validation only logs, so it can never prevent config generation.
    pub(super) fn with_streams(mut self, max_connections: Option<i64>, min_streams: Option<i64>) -> Self {
        let (max_connections, min_streams) = resolve_stream_limits(max_connections, min_streams);
        self.max_connections = max_connections;
        self.min_streams = min_streams;
        self
    }
}

fn resolve_limit(value: Option<i64>, range: std::ops::RangeInclusive<i64>, default: u8, key: &str) -> u8 {
    match value {
        Some(value) if range.contains(&value) => value as u8,
        Some(value) => {
            logging!(
                warn,
                Type::Config,
                "invalid {key}={value} in verge.yaml (expected {}-{}), falling back to {default}",
                range.start(),
                range.end()
            );
            default
        }
        None => default,
    }
}

fn resolve_stream_limits(max_connections: Option<i64>, min_streams: Option<i64>) -> (u8, u8) {
    let max_connections = resolve_limit(
        max_connections,
        MAX_CONNECTIONS_RANGE,
        DEFAULT_MUX_MAX_CONNECTIONS,
        "vless_mux_max_connections",
    );
    let min_streams = resolve_limit(
        min_streams,
        MIN_STREAMS_RANGE,
        DEFAULT_MUX_MIN_STREAMS,
        "vless_mux_min_streams",
    );

    if min_streams > max_connections {
        logging!(
            warn,
            Type::Config,
            "invalid VLESS mux limits in verge.yaml: vless_mux_min_streams={min_streams} > vless_mux_max_connections={max_connections}, falling back to {DEFAULT_MUX_MAX_CONNECTIONS}/{DEFAULT_MUX_MIN_STREAMS}"
        );
        return (DEFAULT_MUX_MAX_CONNECTIONS, DEFAULT_MUX_MIN_STREAMS);
    }

    (max_connections, min_streams)
}

/// Only a TLS+REALITY VLESS node using Vision is a mux candidate.
///
/// The mux inbound disables Vision (`flow` must be absent) but keeps the same
/// REALITY keys, UUID and transport settings, so the derived node is a copy
/// with only the name, `flow`, `port` and `smux` fields changed.
fn is_mux_source(proxy: &Mapping) -> bool {
    proxy.get("type").and_then(Value::as_str) == Some("vless")
        && proxy.get("tls").and_then(Value::as_bool) == Some(true)
        && proxy.get("flow").and_then(Value::as_str) == Some("xtls-rprx-vision")
        && proxy
            .get("reality-opts")
            .and_then(Value::as_mapping)
            .is_some_and(|reality| !reality.is_empty())
}

fn proxy_name(proxy: &Mapping) -> Option<&str> {
    proxy
        .get("name")
        .and_then(Value::as_str)
        .filter(|name| !name.trim().is_empty())
}

fn smux_options(options: VlessMuxOptions) -> Value {
    let mut smux = Mapping::new();
    smux.insert(Value::from("enabled"), Value::from(true));
    smux.insert(Value::from("protocol"), Value::from("smux"));
    smux.insert(Value::from("max-connections"), Value::from(options.max_connections));
    smux.insert(Value::from("min-streams"), Value::from(options.min_streams));
    smux.insert(Value::from("padding"), Value::from(false));
    Value::Mapping(smux)
}

fn derive_proxy(proxy: &Mapping, options: VlessMuxOptions) -> Option<(&str, std::string::String, Value)> {
    if !is_mux_source(proxy) {
        return None;
    }

    let source_name = proxy_name(proxy)?;
    if source_name.ends_with(MUX_SUFFIX) {
        return None;
    }

    let derived_name = format!("{source_name}{MUX_SUFFIX}");
    let mut derived = proxy.clone();
    derived.remove("flow");
    derived.insert(Value::from("name"), Value::from(derived_name.as_str()));
    derived.insert(Value::from("port"), Value::from(options.port));
    derived.insert(Value::from("smux"), smux_options(options));

    Some((source_name, derived_name, Value::Mapping(derived)))
}

/// Selector-style groups receive the derived node as a candidate. Relays are
/// fixed chains, so inserting a member there would silently change their
/// meaning; they are left untouched.
fn accepts_members(group: &Mapping) -> bool {
    matches!(
        group.get("type").and_then(Value::as_str),
        Some("select" | "url-test" | "fallback" | "load-balance")
    )
}

fn member_names(group: &Mapping) -> HashSet<&str> {
    group
        .get("proxies")
        .and_then(Value::as_sequence)
        .map(|members| members.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default()
}

fn collect_derived(
    config: &Mapping,
    options: VlessMuxOptions,
) -> Vec<(std::string::String, std::string::String, Value)> {
    let Some(proxies) = config.get("proxies").and_then(Value::as_sequence) else {
        return Vec::new();
    };

    let existing_names = proxies
        .iter()
        .filter_map(Value::as_mapping)
        .filter_map(proxy_name)
        .map(std::string::ToString::to_string)
        .collect::<HashSet<_>>();

    let mut chosen_names = HashSet::new();
    let mut derived = Vec::new();

    for proxy in proxies {
        let Some(mapping) = proxy.as_mapping() else {
            continue;
        };
        let Some((source_name, derived_name, value)) = derive_proxy(mapping, options) else {
            continue;
        };

        // A user-provided node or a previous derivation already owns this name.
        if existing_names.contains(&derived_name) || !chosen_names.insert(derived_name.clone()) {
            continue;
        }

        derived.push((source_name.to_string(), derived_name, value));
    }

    derived
}

fn add_candidates(config: &mut Mapping, derived: &[(std::string::String, std::string::String, Value)]) {
    let Some(groups) = config.get_mut("proxy-groups").and_then(Value::as_sequence_mut) else {
        return;
    };

    for group in groups {
        let Some(group) = group.as_mapping_mut() else {
            continue;
        };
        if !accepts_members(group) {
            continue;
        }

        let mut present = member_names(group)
            .into_iter()
            .map(std::string::ToString::to_string)
            .collect::<HashSet<_>>();
        let Some(members) = group.get_mut("proxies").and_then(Value::as_sequence_mut) else {
            continue;
        };

        let mut expanded = Vec::with_capacity(members.len() + derived.len());
        for member in members.iter() {
            expanded.push(member.clone());

            let Some(member_name) = member.as_str() else {
                continue;
            };
            for (source_name, derived_name, _) in derived {
                if source_name == member_name && present.insert(derived_name.clone()) {
                    expanded.push(Value::from(derived_name.as_str()));
                }
            }
        }

        *members = expanded;
    }
}

/// Adds a demultiplexed VLESS node for every mux-capable profile node.
///
/// The operation is pure and idempotent: it never removes or edits the original
/// node, skips names that already exist, and returns the config untouched when
/// disabled or when the shape is unexpected. Mux reachability is a runtime
/// concern; generation must stay independent of it.
pub(super) fn apply_vless_mux(mut config: Mapping, options: VlessMuxOptions) -> Mapping {
    if !options.enabled {
        return config;
    }

    let derived = collect_derived(&config, options);
    if derived.is_empty() {
        return config;
    }

    if let Some(proxies) = config.get_mut("proxies").and_then(Value::as_sequence_mut) {
        for (_, _, value) in &derived {
            proxies.push(value.clone());
        }
    }

    add_candidates(&mut config, &derived);
    logging!(
        debug,
        Type::Core,
        "generated {} VLESS mux proxy candidate(s) on port {} (max-connections={}, min-streams={})",
        derived.len(),
        options.port,
        options.max_connections,
        options.min_streams
    );

    config
}

#[cfg(test)]
#[allow(clippy::expect_used, clippy::panic, reason = "tests assert by panicking")]
mod tests {
    use super::{
        DEFAULT_MUX_MAX_CONNECTIONS, DEFAULT_MUX_MIN_STREAMS, DEFAULT_MUX_PORT, VlessMuxOptions, apply_vless_mux,
    };
    use serde_yaml_ng::{Mapping, Value};

    const SAMPLE: &str = r#"
proxies:
  - name: US-443
    type: vless
    server: 203.0.113.10
    port: 443
    uuid: test-only-uuid
    network: tcp
    tls: true
    udp: true
    flow: xtls-rprx-vision
    servername: example.test
    client-fingerprint: chrome
    reality-opts:
      public-key: test-only-public-key
      short-id: "0123abcd"
  - name: Existing-MUX
    type: vless
    server: 203.0.113.11
    port: 8443
    uuid: test-only-uuid-existing
    tls: true
    reality-opts:
      public-key: test-only-public-key
    smux:
      enabled: true
proxy-groups:
  - name: PROXY
    type: select
    proxies:
      - US-443
      - DIRECT
  - name: TAILSCALE
    type: select
    proxies:
      - DIRECT
      - US-443
  - name: FINAL
    type: select
    proxies:
      - PROXY
      - US-443
  - name: RELAY-CHAIN
    type: relay
    proxies:
      - US-443
      - DIRECT
rules:
  - DOMAIN-SUFFIX,example.test,PROXY
"#;

    fn sample() -> Mapping {
        serde_yaml_ng::from_str(SAMPLE).expect("sample config should parse")
    }

    fn proxies(config: &Mapping) -> &Vec<Value> {
        config["proxies"].as_sequence().expect("proxies sequence")
    }

    fn proxy<'a>(config: &'a Mapping, name: &str) -> &'a Mapping {
        proxies(config)
            .iter()
            .filter_map(Value::as_mapping)
            .find(|proxy| proxy["name"].as_str() == Some(name))
            .expect("proxy should exist")
    }

    fn group<'a>(config: &'a Mapping, name: &str) -> &'a Mapping {
        config["proxy-groups"]
            .as_sequence()
            .expect("proxy-groups sequence")
            .iter()
            .filter_map(Value::as_mapping)
            .find(|group| group["name"].as_str() == Some(name))
            .expect("group should exist")
    }

    fn members<'a>(config: &'a Mapping, name: &str) -> Vec<&'a str> {
        group(config, name)["proxies"]
            .as_sequence()
            .expect("group proxies")
            .iter()
            .filter_map(Value::as_str)
            .collect()
    }

    #[test]
    fn a_vision_reality_node_gains_a_mux_twin() {
        let config = apply_vless_mux(sample(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        let derived = proxy(&config, "US-443-MUX");
        assert_eq!(derived["port"], Value::from(DEFAULT_MUX_PORT));
        assert!(!derived.contains_key("flow"));
        assert_eq!(derived["smux"]["enabled"], Value::from(true));
        assert_eq!(derived["smux"]["protocol"], Value::from("smux"));
        assert_eq!(
            derived["smux"]["max-connections"],
            Value::from(DEFAULT_MUX_MAX_CONNECTIONS)
        );
        assert_eq!(derived["smux"]["min-streams"], Value::from(DEFAULT_MUX_MIN_STREAMS));
        assert_eq!(derived["smux"]["padding"], Value::from(false));
        assert_eq!(derived["uuid"], proxy(&config, "US-443")["uuid"]);
    }

    #[test]
    fn the_default_mux_limits_are_eight_connections_and_two_streams() {
        assert_eq!(DEFAULT_MUX_MAX_CONNECTIONS, 8);
        assert_eq!(DEFAULT_MUX_MIN_STREAMS, 2);

        let config = apply_vless_mux(sample(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));
        assert_eq!(proxy(&config, "US-443-MUX")["smux"]["max-connections"], Value::from(8));
        assert_eq!(proxy(&config, "US-443-MUX")["smux"]["min-streams"], Value::from(2));
    }

    #[test]
    fn configured_mux_limits_are_applied() {
        let options = VlessMuxOptions::new(true, DEFAULT_MUX_PORT).with_streams(Some(16), Some(1));
        let config = apply_vless_mux(sample(), options);

        assert_eq!(proxy(&config, "US-443-MUX")["smux"]["max-connections"], Value::from(16));
        assert_eq!(proxy(&config, "US-443-MUX")["smux"]["min-streams"], Value::from(1));
    }

    #[test]
    fn out_of_range_mux_limits_fall_back_individually() {
        let cases = [
            (Some(0), Some(0), (8, 2)),
            (Some(33), Some(65), (8, 2)),
            (Some(-1), Some(-1), (8, 2)),
            (Some(32), Some(32), (32, 32)),
            (Some(1), Some(1), (1, 1)),
        ];

        for (max, min, (expected_max, expected_min)) in cases {
            let options = VlessMuxOptions::new(true, DEFAULT_MUX_PORT).with_streams(max, min);
            assert_eq!(
                (options.max_connections, options.min_streams),
                (expected_max, expected_min),
                "unexpected fallback for max={max:?}, min={min:?}"
            );
        }
    }

    #[test]
    fn the_smux_block_contains_only_the_expected_parameters() {
        let config = apply_vless_mux(sample(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));
        let smux = proxy(&config, "US-443-MUX")["smux"].as_mapping().expect("smux mapping");
        let keys = smux
            .keys()
            .filter_map(Value::as_str)
            .collect::<std::collections::BTreeSet<_>>();

        assert_eq!(
            keys,
            ["enabled", "max-connections", "min-streams", "padding", "protocol"]
                .into_iter()
                .collect::<std::collections::BTreeSet<_>>()
        );
    }

    #[test]
    fn inconsistent_mux_limits_fall_back_to_the_default_pair() {
        let options = VlessMuxOptions::new(true, DEFAULT_MUX_PORT).with_streams(Some(2), Some(8));

        assert_eq!(options.max_connections, DEFAULT_MUX_MAX_CONNECTIONS);
        assert_eq!(options.min_streams, DEFAULT_MUX_MIN_STREAMS);
    }

    #[test]
    fn invalid_limits_still_generate_the_config() {
        let options = VlessMuxOptions::new(true, DEFAULT_MUX_PORT).with_streams(Some(999), Some(0));
        let config = apply_vless_mux(sample(), options);

        assert_eq!(proxy(&config, "US-443-MUX")["smux"]["max-connections"], Value::from(8));
        assert_eq!(proxy(&config, "US-443-MUX")["smux"]["min-streams"], Value::from(2));
    }

    #[test]
    fn the_original_node_and_rules_are_untouched() {
        let source = sample();
        let config = apply_vless_mux(source.clone(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        assert_eq!(proxy(&config, "US-443"), proxy(&source, "US-443"));
        assert_eq!(config["rules"], source["rules"]);
    }

    #[test]
    fn derived_nodes_join_selector_groups_but_not_relays() {
        let config = apply_vless_mux(sample(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        assert_eq!(members(&config, "PROXY"), ["US-443", "US-443-MUX", "DIRECT"]);
        assert_eq!(members(&config, "TAILSCALE"), ["DIRECT", "US-443", "US-443-MUX"]);
        assert_eq!(members(&config, "FINAL"), ["PROXY", "US-443", "US-443-MUX"]);
        assert_eq!(members(&config, "RELAY-CHAIN"), ["US-443", "DIRECT"]);
    }

    #[test]
    fn running_twice_does_not_duplicate_anything() {
        let once = apply_vless_mux(sample(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));
        let twice = apply_vless_mux(once.clone(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        assert_eq!(twice, once);
        assert_eq!(proxies(&twice).len(), 3);
        assert_eq!(members(&twice, "PROXY"), ["US-443", "US-443-MUX", "DIRECT"]);
    }

    #[test]
    fn disabling_the_switch_leaves_the_config_alone() {
        let source = sample();
        let config = apply_vless_mux(source.clone(), VlessMuxOptions::new(false, 9443));

        assert_eq!(config, source);
    }

    #[test]
    fn a_configured_port_is_used_and_zero_falls_back_to_the_default() {
        let custom = apply_vless_mux(sample(), VlessMuxOptions::new(true, 9443));
        assert_eq!(proxy(&custom, "US-443-MUX")["port"], Value::from(9443));

        let zero = apply_vless_mux(sample(), VlessMuxOptions::new(true, 0));
        assert_eq!(proxy(&zero, "US-443-MUX")["port"], Value::from(DEFAULT_MUX_PORT));
    }

    #[test]
    fn non_candidates_are_not_derived() {
        for (field, value) in [
            ("type", Value::from("vmess")),
            ("tls", Value::from(false)),
            ("flow", Value::from("")),
            ("reality-opts", Value::Mapping(Mapping::new())),
        ] {
            let mut config = sample();
            let source = config["proxies"]
                .as_sequence_mut()
                .expect("proxies")
                .first_mut()
                .and_then(Value::as_mapping_mut)
                .expect("first proxy");
            source.insert(Value::from(field), value);

            let result = apply_vless_mux(config, VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

            assert!(
                proxies(&result).len() == 2,
                "a node without {field}=mux-capable must not gain a twin"
            );
        }
    }

    #[test]
    fn an_existing_twin_name_is_never_overwritten() {
        let mut config = sample();
        let existing = serde_yaml_ng::from_str::<Mapping>("name: US-443-MUX\ntype: direct").expect("fixture");
        config["proxies"]
            .as_sequence_mut()
            .expect("proxies")
            .push(Value::Mapping(existing));

        let result = apply_vless_mux(config, VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        assert_eq!(proxy(&result, "US-443-MUX")["type"], Value::from("direct"));
        assert_eq!(proxies(&result).len(), 3);
    }

    #[test]
    fn malformed_config_shapes_are_passed_through() {
        let mut config = Mapping::new();
        config.insert(Value::from("proxies"), Value::from("not-a-sequence"));
        config.insert(Value::from("proxy-groups"), Value::from(7));

        let result = apply_vless_mux(config.clone(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        assert_eq!(result, config);
    }

    #[test]
    fn the_twin_carries_no_values_beyond_the_source() {
        let source = sample();
        let config = apply_vless_mux(source.clone(), VlessMuxOptions::new(true, DEFAULT_MUX_PORT));

        let original = proxy(&source, "US-443");
        let derived = proxy(&config, "US-443-MUX");
        let expected: Vec<_> = original
            .keys()
            .filter(|key| key.as_str() != Some("name") && key.as_str() != Some("port") && key.as_str() != Some("flow"))
            .map(|key| (key.clone(), original[key].clone()))
            .collect();

        for (key, value) in expected {
            assert_eq!(derived.get(&key), Some(&value), "field {key:?} must be copied as-is");
        }
        assert_eq!(derived.len(), original.len());
    }
}
