//! The tray menu the core describes on stdout (design D4, D7). The core decides the
//! contents; the shell only parses and renders them.

use serde::Deserialize;

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum TrayAction {
    Open,
    Navigate,
    Quit,
    Retry,
}

#[derive(Clone, Debug, Deserialize)]
#[expect(dead_code, reason = "read when the tray is rendered (task 5.2)")]
pub struct TrayItem {
    pub id: String,
    pub label: String,
    pub action: TrayAction,
    pub page: Option<String>,
}

#[derive(Clone, Debug, Deserialize)]
#[cfg_attr(
    not(test),
    expect(dead_code, reason = "read when the tray is rendered (task 5.2)")
)]
pub struct TrayModel {
    pub items: Vec<TrayItem>,
}

/// Returns `None` for anything that is not a complete, well-formed `TRAY` line.
pub fn parse_menu(line: &str) -> Option<TrayModel> {
    serde_json::from_str(line.trim().strip_prefix("TRAY ")?).ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_a_menu() {
        let line = r#"TRAY {"items":[{"id":"open","label":"Open","action":"open"}]}"#;
        assert_eq!(parse_menu(line).map(|m| m.items.len()), Some(1));
    }

    #[test]
    fn parses_every_action_and_a_page_from_a_crlf_line() {
        let line = concat!(
            r#"TRAY {"items":[{"id":"a","label":"A","action":"open"},"#,
            r#"{"id":"b","label":"B","action":"navigate","page":"/settings"},"#,
            r#"{"id":"c","label":"C","action":"quit"},"#,
            r#"{"id":"d","label":"D","action":"retry"}]}"#,
            "\r\n"
        );
        assert_eq!(parse_menu(line).map(|m| m.items.len()), Some(4));
    }

    #[test]
    fn ignores_garbage() {
        for l in [
            "TRAY nope",
            "TRAY {}",
            r#"TRAY {"items":[{"id":"x","label":"X","action":"format-disk"}]}"#,
            "hello",
        ] {
            assert!(parse_menu(l).is_none());
        }
    }
}
