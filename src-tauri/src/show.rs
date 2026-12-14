//! The core's `SHOW` line: it wants the window forward, optionally on a page (design D10).

use serde::Deserialize;

const MAX_PAGE_CHARS: usize = 200;

#[derive(Debug, Deserialize, PartialEq)]
pub struct ShowRequest {
    #[serde(default)]
    pub page: Option<String>,
}

/// Returns `None` for anything that is not a complete, well-formed `SHOW` line, including
/// one whose page is not an app path.
pub fn parse_show(line: &str) -> Option<ShowRequest> {
    let request: ShowRequest = serde_json::from_str(line.trim().strip_prefix("SHOW ")?).ok()?;
    request.page.as_deref().is_none_or(is_app_path).then_some(request)
}

/// Starts with `/` (so it has no scheme), is not `//host`, is short and has no control characters.
fn is_app_path(page: &str) -> bool {
    page.starts_with('/')
        && !page.starts_with("//")
        && page.chars().count() <= MAX_PAGE_CHARS
        && !page.chars().any(char::is_control)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn page(line: &str) -> Option<Option<String>> {
        parse_show(line).map(|r| r.page)
    }

    #[test]
    fn accepts_no_page() {
        assert_eq!(page("SHOW {}"), Some(None));
        assert_eq!(page("SHOW {}\r\n"), Some(None));
    }

    #[test]
    fn accepts_an_app_path_with_a_query() {
        assert_eq!(
            page(r#"SHOW {"page":"/settings/updates?install=1"}"#),
            Some(Some("/settings/updates?install=1".into()))
        );
        assert_eq!(page(r#"SHOW {"page": "/a:b"}"#), Some(Some("/a:b".into())));
    }

    #[test]
    fn accepts_a_page_of_200_characters() {
        let line = format!(r#"SHOW {{"page":"/{}"}}"#, "a".repeat(199));
        assert!(parse_show(&line).is_some());
    }

    #[test]
    fn rejects_anything_that_is_not_an_app_path() {
        let long = format!(r#"SHOW {{"page":"/{}"}}"#, "a".repeat(200));
        for line in [
            r#"SHOW {"page":"https://x"}"#,
            r#"SHOW {"page":"//evil"}"#,
            r#"SHOW {"page":"settings"}"#,
            r#"SHOW {"page":""}"#,
            r#"SHOW {"page":"javascript:alert(1)"}"#,
            r#"SHOW {"page":"/a\nb"}"#,
            r#"SHOW {"page":"/a\u007f"}"#,
            r#"SHOW {"page":5}"#,
            long.as_str(),
        ] {
            assert!(parse_show(line).is_none(), "{line}");
        }
    }

    #[test]
    fn rejects_bad_lines() {
        for line in ["SHOW", "SHOW nope", "SHOW [", "TRAY {}", "hello", "SHOW"] {
            assert!(parse_show(line).is_none(), "{line}");
        }
    }
}
