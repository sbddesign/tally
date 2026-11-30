//! Application state and key handling. This module does no I/O; the main loop
//! feeds it terminal keys and agent events and acts on the [`Outgoing`] values
//! it returns.

use std::collections::{HashMap, VecDeque};

use crossterm::event::{KeyCode, KeyEvent, KeyEventKind, KeyModifiers};
use serde_json::{Map, Value};

use crate::agent::{AgentEvent, AgentMsg, Book, TuiMsg};

/// How many stderr lines to keep for the debug pane.
pub const STDERR_CAPACITY: usize = 200;

/// One item in the transcript.
#[derive(Debug, Clone, PartialEq)]
pub enum Entry {
    User(String),
    Agent(String),
    ToolCall {
        tool: String,
        args: Map<String, Value>,
    },
    ToolResult {
        tool: String,
        result: String,
    },
    System(String),
    Error(String),
}

/// Info from the agent's `ready` message, shown in the header.
#[derive(Debug, Clone, PartialEq)]
pub struct AgentInfo {
    pub model: String,
    pub server: String,
    pub server_ok: bool,
    pub today: Option<String>,
}

/// A request that has been sent but not yet answered.
#[derive(Debug, Clone, PartialEq)]
pub struct InFlight {
    pub id: u64,
    pub status: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct PendingApproval {
    pub id: u64,
    pub book_id: String,
    pub request_id: String,
    pub summary: String,
    pub delete_selected: bool,
    pub scroll: usize,
}

/// Something the main loop must do as a result of a key press.
#[derive(Debug, Clone, PartialEq)]
pub enum Outgoing {
    Send(TuiMsg),
    Quit,
}

#[derive(Debug)]
pub struct App {
    pub entries: Vec<Entry>,
    pub books: Vec<Book>,
    pub active_book: Option<Book>,
    pub book_picker: bool,
    pub picker_index: usize,
    pub selecting_book: bool,
    transcripts: HashMap<String, (Vec<Entry>, usize)>,
    pub input: String,
    /// Cursor position in `input`, in chars.
    pub cursor: usize,
    pub next_id: u64,
    pub in_flight: Option<InFlight>,
    pub approval: Option<PendingApproval>,
    pub info: Option<AgentInfo>,
    /// Lines scrolled up from the bottom of the transcript (0 = pinned to bottom).
    pub scroll: usize,
    pub show_tool_results: bool,
    pub show_debug: bool,
    pub stderr_lines: VecDeque<String>,
    pub tick: u64,
    /// True once the child's stdout has closed.
    pub agent_gone: bool,
    /// Set when the agent could not be spawned; the UI shows an error screen.
    pub spawn_error: Option<SpawnError>,
    /// The command that was (attempted to be) run.
    pub command: Vec<String>,
    pub should_quit: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SpawnError {
    pub message: String,
}

impl App {
    pub fn new(command: Vec<String>) -> Self {
        Self {
            entries: Vec::new(),
            books: Vec::new(),
            active_book: None,
            book_picker: false,
            picker_index: 0,
            selecting_book: false,
            transcripts: HashMap::new(),
            input: String::new(),
            cursor: 0,
            next_id: 1,
            in_flight: None,
            approval: None,
            info: None,
            scroll: 0,
            show_tool_results: false,
            show_debug: false,
            stderr_lines: VecDeque::with_capacity(STDERR_CAPACITY),
            tick: 0,
            agent_gone: false,
            spawn_error: None,
            command,
            should_quit: false,
        }
    }

    pub fn command_string(&self) -> String {
        self.command.join(" ")
    }

    /// Whether the user may submit a new message right now.
    pub fn can_submit(&self) -> bool {
        !self.selecting_book
            && self.in_flight.is_none()
            && self.info.is_some()
            && !self.agent_gone
            && self.spawn_error.is_none()
            && !self.input.trim().is_empty()
    }

    pub fn on_tick(&mut self) {
        self.tick = self.tick.wrapping_add(1);
    }

    /// Apply an event coming from the agent process.
    pub fn on_agent_event(&mut self, ev: AgentEvent) {
        match ev {
            AgentEvent::Msg(msg) => self.on_agent_msg(msg),
            AgentEvent::Malformed(line) => self.push_stderr(format!("[malformed stdout] {line}")),
            AgentEvent::Stderr(line) => self.push_stderr(line),
            AgentEvent::Eof => {
                if !self.agent_gone {
                    self.agent_gone = true;
                    self.in_flight = None;
                    self.approval = None;
                    self.entries.push(Entry::System(
                        "agent process exited (press F2 for its log, Ctrl-C to quit)".into(),
                    ));
                }
            }
        }
    }

    fn on_agent_msg(&mut self, msg: AgentMsg) {
        match msg {
            AgentMsg::ApprovalRequest {
                id,
                book_id,
                request_id,
                tool,
                summary,
            } => {
                if self.in_flight.as_ref().map(|f| f.id) == Some(id)
                    && self.active_book.as_ref().map(|b| &b.id) == Some(&book_id)
                    && self.approval.is_none()
                    && matches!(tool.as_str(), "delete_account" | "delete_transaction")
                {
                    self.approval = Some(PendingApproval {
                        id,
                        book_id,
                        request_id,
                        summary,
                        delete_selected: false,
                        scroll: 0,
                    });
                }
            }
            AgentMsg::ApprovalClosed {
                id,
                book_id,
                request_id,
            } => {
                if self.approval.as_ref().is_some_and(|p| {
                    p.id == id && p.book_id == book_id && p.request_id == request_id
                }) {
                    self.approval = None;
                    self.entries.push(Entry::System(
                        "Deletion confirmation expired or closed; no approval sent.".into(),
                    ));
                }
            }
            AgentMsg::Books { books } => {
                self.books = books;
                self.picker_index = self.picker_index.min(self.books.len().saturating_sub(1));
                if self.active_book.is_none() {
                    self.book_picker = true;
                }
            }
            AgentMsg::BookSelected { book_id, name } => {
                self.approval = None;
                if self.active_book.as_ref().map(|b| &b.id) != Some(&book_id) {
                    if let Some(previous) = &self.active_book {
                        self.transcripts.insert(
                            previous.id.clone(),
                            (std::mem::take(&mut self.entries), self.scroll),
                        );
                    } else {
                        self.entries.clear();
                    }
                    let (entries, scroll) = self.transcripts.remove(&book_id).unwrap_or_default();
                    self.entries = entries;
                    self.scroll = scroll;
                }
                self.active_book = Some(Book { id: book_id, name });
                self.selecting_book = false;
                self.book_picker = false;
            }
            AgentMsg::Ready {
                model,
                server,
                server_ok,
                today,
            } => {
                if !server_ok {
                    self.entries.push(Entry::System(format!(
                        "warning: cannot reach tally server at {server}"
                    )));
                }
                self.info = Some(AgentInfo {
                    model,
                    server,
                    server_ok,
                    today,
                });
            }
            AgentMsg::Status { text, .. } => {
                if let Some(f) = &mut self.in_flight {
                    f.status = text;
                }
            }
            AgentMsg::ToolCall { tool, args, .. } => {
                self.entries.push(Entry::ToolCall { tool, args });
            }
            AgentMsg::ToolResult { tool, result, .. } => {
                self.entries.push(Entry::ToolResult { tool, result });
            }
            AgentMsg::Answer { text, .. } => {
                self.approval = None;
                self.in_flight = None;
                self.entries.push(Entry::Agent(text));
            }
            AgentMsg::Error { text, .. } => {
                self.approval = None;
                self.selecting_book = false;
                self.in_flight = None;
                self.entries.push(Entry::Error(text));
            }
            AgentMsg::Bye => {
                self.approval = None;
                self.entries
                    .push(Entry::System("agent said goodbye".into()));
            }
        }
    }

    fn push_stderr(&mut self, line: String) {
        if self.stderr_lines.len() >= STDERR_CAPACITY {
            self.stderr_lines.pop_front();
        }
        self.stderr_lines.push_back(line);
    }

    /// Handle a terminal key press. Returns what (if anything) the main loop should do.
    pub fn on_key(&mut self, key: KeyEvent) -> Option<Outgoing> {
        if key.kind == KeyEventKind::Release {
            return None;
        }
        if self.spawn_error.is_some() {
            return self.on_key_error_screen(key);
        }
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        if self.approval.is_some() {
            if ctrl && key.code == KeyCode::Char('c') {
                self.approval = None;
                self.should_quit = true;
                return Some(Outgoing::Quit);
            }
            if ctrl || key.kind != KeyEventKind::Press {
                return None;
            }
            let pending = self.approval.as_mut().unwrap();
            match key.code {
                KeyCode::Tab | KeyCode::BackTab => {
                    pending.delete_selected = !pending.delete_selected
                }
                KeyCode::Left => pending.delete_selected = false,
                KeyCode::Right => pending.delete_selected = true,
                KeyCode::Up => pending.scroll = pending.scroll.saturating_sub(1),
                KeyCode::Down => pending.scroll = pending.scroll.saturating_add(1),
                KeyCode::PageUp => pending.scroll = pending.scroll.saturating_sub(10),
                KeyCode::PageDown => pending.scroll = pending.scroll.saturating_add(10),
                KeyCode::Enter | KeyCode::Esc => {
                    let pending = self.approval.take().unwrap();
                    let approved = key.code == KeyCode::Enter && pending.delete_selected;
                    self.entries.push(Entry::System(
                        if approved {
                            "Approved this deletion request."
                        } else {
                            "Declined deletion; no delete request sent."
                        }
                        .into(),
                    ));
                    return Some(Outgoing::Send(TuiMsg::ApprovalResponse {
                        id: pending.id,
                        book_id: pending.book_id,
                        request_id: pending.request_id,
                        approved,
                    }));
                }
                _ => {}
            }
            return None;
        }
        if self.book_picker && !ctrl {
            match key.code {
                KeyCode::Esc => {
                    self.book_picker = false;
                }
                KeyCode::Up => {
                    self.picker_index = self.picker_index.saturating_sub(1);
                }
                KeyCode::Down => {
                    self.picker_index =
                        (self.picker_index + 1).min(self.books.len().saturating_sub(1));
                }
                KeyCode::Enter if self.in_flight.is_none() && !self.selecting_book => {
                    if let Some(book) = self.books.get(self.picker_index) {
                        self.selecting_book = true;
                        return Some(Outgoing::Send(TuiMsg::SelectBook {
                            book_id: book.id.clone(),
                        }));
                    }
                }
                _ => {}
            }
            return None;
        }
        match (key.code, ctrl) {
            (KeyCode::Char('c'), true) | (KeyCode::Esc, _) => {
                self.should_quit = true;
                Some(Outgoing::Quit)
            }
            (KeyCode::Char('r'), true) => {
                if self.in_flight.is_some() || self.selecting_book {
                    return None;
                }
                self.entries.clear();
                self.in_flight = None;
                self.scroll = 0;
                self.entries
                    .push(Entry::System("conversation reset".into()));
                Some(Outgoing::Send(TuiMsg::Reset))
            }
            (KeyCode::Char('l'), true) | (KeyCode::F(2), _) => {
                self.show_debug = !self.show_debug;
                None
            }
            (KeyCode::Tab, _) | (KeyCode::BackTab, _) => {
                self.show_tool_results = !self.show_tool_results;
                None
            }
            (KeyCode::Enter, _) => self.submit(),
            (KeyCode::Up, _) => {
                self.scroll = self.scroll.saturating_add(1);
                None
            }
            (KeyCode::Down, _) => {
                self.scroll = self.scroll.saturating_sub(1);
                None
            }
            (KeyCode::PageUp, _) => {
                self.scroll = self.scroll.saturating_add(10);
                None
            }
            (KeyCode::PageDown, _) => {
                self.scroll = self.scroll.saturating_sub(10);
                None
            }
            (KeyCode::Left, _) | (KeyCode::Char('b'), true) => {
                self.cursor = self.cursor.saturating_sub(1);
                None
            }
            (KeyCode::Right, _) | (KeyCode::Char('f'), true) => {
                self.cursor = (self.cursor + 1).min(self.input_len());
                None
            }
            (KeyCode::Home, _) | (KeyCode::Char('a'), true) => {
                self.cursor = 0;
                None
            }
            (KeyCode::End, _) | (KeyCode::Char('e'), true) => {
                self.cursor = self.input_len();
                None
            }
            (KeyCode::Char('u'), true) => {
                self.input.clear();
                self.cursor = 0;
                None
            }
            (KeyCode::Char('w'), true) => {
                self.delete_word_back();
                None
            }
            (KeyCode::Backspace, _) => {
                if self.cursor > 0 {
                    let idx = self.byte_index(self.cursor - 1);
                    self.input.remove(idx);
                    self.cursor -= 1;
                }
                None
            }
            (KeyCode::Delete, _) => {
                if self.cursor < self.input_len() {
                    let idx = self.byte_index(self.cursor);
                    self.input.remove(idx);
                }
                None
            }
            (KeyCode::Char(c), _) => {
                self.insert_str(&c.to_string());
                None
            }
            _ => None,
        }
    }

    fn on_key_error_screen(&mut self, key: KeyEvent) -> Option<Outgoing> {
        let ctrl = key.modifiers.contains(KeyModifiers::CONTROL);
        match key.code {
            KeyCode::Char('q') | KeyCode::Esc => {
                self.should_quit = true;
                Some(Outgoing::Quit)
            }
            KeyCode::Char('c') if ctrl => {
                self.should_quit = true;
                Some(Outgoing::Quit)
            }
            _ => None,
        }
    }

    /// Insert pasted text at the cursor (newlines become spaces: single-line input).
    pub fn on_paste(&mut self, text: &str) {
        if self.approval.is_some() {
            return;
        }
        let cleaned: String = text
            .chars()
            .map(|c| if c == '\n' || c == '\r' { ' ' } else { c })
            .collect();
        self.insert_str(&cleaned);
    }

    fn submit(&mut self) -> Option<Outgoing> {
        if !self.can_submit() {
            return None;
        }
        let text = std::mem::take(&mut self.input).trim().to_owned();
        self.cursor = 0;
        if text == "/book" {
            self.book_picker = true;
            return Some(Outgoing::Send(TuiMsg::Books));
        }
        if let Some(book_id) = text.strip_prefix("/book ") {
            self.selecting_book = true;
            return Some(Outgoing::Send(TuiMsg::SelectBook {
                book_id: book_id.trim().to_owned(),
            }));
        }
        if text == "/reset" {
            self.entries.clear();
            self.scroll = 0;
            return Some(Outgoing::Send(TuiMsg::Reset));
        }
        if self.active_book.is_none() && !self.books.is_empty() {
            self.book_picker = true;
            return None;
        }
        let id = self.next_id;
        self.next_id += 1;
        self.entries.push(Entry::User(text.clone()));
        self.in_flight = Some(InFlight {
            id,
            status: "sending".into(),
        });
        self.scroll = 0;
        Some(Outgoing::Send(match &self.active_book {
            Some(book) => TuiMsg::BookAsk {
                id,
                text,
                book_id: book.id.clone(),
            },
            None => TuiMsg::Ask { id, text },
        }))
    }

    fn insert_str(&mut self, s: &str) {
        let idx = self.byte_index(self.cursor);
        self.input.insert_str(idx, s);
        self.cursor += s.chars().count();
    }

    fn delete_word_back(&mut self) {
        let chars: Vec<char> = self.input.chars().collect();
        let mut i = self.cursor;
        while i > 0 && chars[i - 1].is_whitespace() {
            i -= 1;
        }
        while i > 0 && !chars[i - 1].is_whitespace() {
            i -= 1;
        }
        let start = self.byte_index(i);
        let end = self.byte_index(self.cursor);
        self.input.replace_range(start..end, "");
        self.cursor = i;
    }

    fn input_len(&self) -> usize {
        self.input.chars().count()
    }

    fn byte_index(&self, char_pos: usize) -> usize {
        self.input
            .char_indices()
            .nth(char_pos)
            .map(|(i, _)| i)
            .unwrap_or(self.input.len())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(code: KeyCode) -> KeyEvent {
        KeyEvent::new(code, KeyModifiers::NONE)
    }
    fn ctrl(c: char) -> KeyEvent {
        KeyEvent::new(KeyCode::Char(c), KeyModifiers::CONTROL)
    }
    fn ready_app() -> App {
        let mut app = App::new(vec!["fake".into()]);
        app.on_agent_event(AgentEvent::Msg(AgentMsg::Ready {
            model: "m".into(),
            server: "http://127.0.0.1:8420".into(),
            server_ok: true,
            today: Some("2026-08-22".into()),
        }));
        app
    }
    fn type_str(app: &mut App, s: &str) {
        for c in s.chars() {
            app.on_key(key(KeyCode::Char(c)));
        }
    }

    fn approval_app() -> App {
        let mut app = ready_app();
        app.active_book = Some(Book {
            id: "default".into(),
            name: "Personal".into(),
        });
        type_str(&mut app, "delete account");
        app.on_key(key(KeyCode::Enter));
        app.on_agent_msg(AgentMsg::ApprovalRequest {
            id: 1,
            book_id: "default".into(),
            request_id: "single-use".into(),
            tool: "delete_account".into(),
            summary: "Book: default\nAccount: assets:unused".into(),
        });
        app
    }

    #[test]
    fn deletion_defaults_to_cancel_and_escape_cancels() {
        for code in [KeyCode::Enter, KeyCode::Esc] {
            let mut app = approval_app();
            assert!(app.approval.is_some());
            app.on_paste("y\n{\"approved\":true}");
            type_str(&mut app, "yes");
            assert!(app.input.is_empty());
            assert_eq!(app.on_key(ctrl('r')), None);
            assert_eq!(
                app.on_key(key(code)),
                Some(Outgoing::Send(TuiMsg::ApprovalResponse {
                    id: 1,
                    book_id: "default".into(),
                    request_id: "single-use".into(),
                    approved: false,
                }))
            );
            assert!(app.approval.is_none() && !app.should_quit);
            assert!(app.in_flight.is_some());
        }
    }

    #[test]
    fn explicit_selection_approves_once_and_quit_never_approves() {
        let mut app = approval_app();
        app.on_key(key(KeyCode::Tab));
        assert_eq!(
            app.on_key(key(KeyCode::Enter)),
            Some(Outgoing::Send(TuiMsg::ApprovalResponse {
                id: 1,
                book_id: "default".into(),
                request_id: "single-use".into(),
                approved: true,
            }))
        );
        assert_eq!(app.on_key(key(KeyCode::Enter)), None);
        let mut app = approval_app();
        app.on_key(key(KeyCode::Tab));
        assert_eq!(app.on_key(ctrl('c')), Some(Outgoing::Quit));
        assert!(app.approval.is_none());
    }

    #[test]
    fn stale_requests_and_closures_cannot_replace_approval() {
        let mut app = approval_app();
        app.on_agent_msg(AgentMsg::ApprovalClosed {
            id: 1,
            book_id: "work".into(),
            request_id: "single-use".into(),
        });
        assert!(app.approval.is_some());
        app.on_agent_msg(AgentMsg::ApprovalClosed {
            id: 1,
            book_id: "default".into(),
            request_id: "single-use".into(),
        });
        assert!(app.approval.is_none());
        app.on_agent_msg(AgentMsg::ApprovalRequest {
            id: 2,
            book_id: "default".into(),
            request_id: "stale".into(),
            tool: "delete_account".into(),
            summary: "stale".into(),
        });
        assert!(app.approval.is_none());
        let mut app = approval_app();
        app.on_agent_event(AgentEvent::Eof);
        assert!(app.approval.is_none());
    }

    #[test]
    fn cannot_submit_before_ready() {
        let mut app = App::new(vec!["fake".into()]);
        type_str(&mut app, "hi");
        assert_eq!(app.on_key(key(KeyCode::Enter)), None);
        assert_eq!(app.entries, vec![]);
    }

    #[test]
    fn submit_increments_ids_and_blocks_until_answer() {
        let mut app = ready_app();
        type_str(&mut app, "net worth?");
        let out = app.on_key(key(KeyCode::Enter));
        assert_eq!(
            out,
            Some(Outgoing::Send(TuiMsg::Ask {
                id: 1,
                text: "net worth?".into()
            }))
        );
        assert_eq!(app.input, "");
        assert!(app.in_flight.is_some());

        // Typing is allowed, submitting is not, while in flight.
        type_str(&mut app, "again");
        assert_eq!(app.on_key(key(KeyCode::Enter)), None);

        app.on_agent_event(AgentEvent::Msg(AgentMsg::Status {
            id: Some(1),
            text: "thinking".into(),
        }));
        assert_eq!(app.in_flight.as_ref().unwrap().status, "thinking");

        app.on_agent_event(AgentEvent::Msg(AgentMsg::Answer {
            id: Some(1),
            text: "lots".into(),
        }));
        assert!(app.in_flight.is_none());
        assert_eq!(app.entries.last(), Some(&Entry::Agent("lots".into())));

        let out = app.on_key(key(KeyCode::Enter));
        assert!(matches!(
            out,
            Some(Outgoing::Send(TuiMsg::Ask { id: 2, .. }))
        ));
    }

    #[test]
    fn error_clears_in_flight() {
        let mut app = ready_app();
        type_str(&mut app, "x");
        app.on_key(key(KeyCode::Enter));
        app.on_agent_event(AgentEvent::Msg(AgentMsg::Error {
            id: None,
            text: "nope".into(),
        }));
        assert!(app.in_flight.is_none());
        assert_eq!(app.entries.last(), Some(&Entry::Error("nope".into())));
    }

    #[test]
    fn ctrl_r_resets() {
        let mut app = ready_app();
        type_str(&mut app, "x");
        app.on_key(key(KeyCode::Enter));
        assert_eq!(app.on_key(ctrl('r')), None); // active requests cannot be reset
        app.on_agent_msg(AgentMsg::Answer {
            id: Some(1),
            text: "done".into(),
        });
        assert_eq!(app.on_key(ctrl('r')), Some(Outgoing::Send(TuiMsg::Reset)));
        assert_eq!(
            app.entries,
            vec![Entry::System("conversation reset".into())]
        );
        assert!(app.in_flight.is_none());
    }

    #[test]
    fn quit_keys() {
        let mut app = ready_app();
        assert_eq!(app.on_key(ctrl('c')), Some(Outgoing::Quit));
        let mut app = ready_app();
        assert_eq!(app.on_key(key(KeyCode::Esc)), Some(Outgoing::Quit));
        assert!(app.should_quit);
    }

    #[test]
    fn toggles() {
        let mut app = ready_app();
        assert!(!app.show_tool_results);
        app.on_key(key(KeyCode::Tab));
        assert!(app.show_tool_results);
        app.on_key(key(KeyCode::F(2)));
        assert!(app.show_debug);
        app.on_key(ctrl('l'));
        assert!(!app.show_debug);
    }

    #[test]
    fn editing_is_char_aware() {
        let mut app = ready_app();
        type_str(&mut app, "héllo");
        app.on_key(key(KeyCode::Left));
        app.on_key(key(KeyCode::Left));
        app.on_key(key(KeyCode::Backspace));
        assert_eq!(app.input, "hélo");
        app.on_key(key(KeyCode::Home));
        app.on_key(key(KeyCode::Delete));
        assert_eq!(app.input, "élo");
        app.on_key(key(KeyCode::End));
        app.on_key(ctrl('w'));
        assert_eq!(app.input, "");
        app.on_paste("a\nb");
        assert_eq!(app.input, "a b");
    }

    #[test]
    fn stderr_ring_buffer_is_bounded() {
        let mut app = ready_app();
        for i in 0..(STDERR_CAPACITY + 5) {
            app.on_agent_event(AgentEvent::Stderr(format!("line {i}")));
        }
        assert_eq!(app.stderr_lines.len(), STDERR_CAPACITY);
        assert_eq!(app.stderr_lines.front().unwrap(), "line 5");
    }

    #[test]
    fn eof_marks_agent_gone() {
        let mut app = ready_app();
        type_str(&mut app, "x");
        app.on_key(key(KeyCode::Enter));
        app.on_agent_event(AgentEvent::Eof);
        assert!(app.agent_gone);
        assert!(app.in_flight.is_none());
        assert!(!app.can_submit());
    }
    #[test]
    fn book_selection_restores_transcripts_and_blocks_busy_switch() {
        let mut app = ready_app();
        app.on_agent_msg(AgentMsg::Books {
            books: vec![
                Book {
                    id: "default".into(),
                    name: "Personal".into(),
                },
                Book {
                    id: "work".into(),
                    name: "Business".into(),
                },
            ],
        });
        assert!(app.book_picker);
        app.on_agent_msg(AgentMsg::BookSelected {
            book_id: "default".into(),
            name: "Personal".into(),
        });
        type_str(&mut app, "personal question");
        assert_eq!(
            app.on_key(key(KeyCode::Enter)),
            Some(Outgoing::Send(TuiMsg::BookAsk {
                id: 1,
                text: "personal question".into(),
                book_id: "default".into()
            }))
        );
        type_str(&mut app, "/book");
        assert_eq!(app.on_key(key(KeyCode::Enter)), None);
        assert!(!app.book_picker);
        app.on_agent_msg(AgentMsg::Answer {
            id: Some(1),
            text: "personal answer".into(),
        });
        assert_eq!(
            app.on_key(key(KeyCode::Enter)),
            Some(Outgoing::Send(TuiMsg::Books))
        );
        assert!(app.book_picker);
        app.on_key(key(KeyCode::Down));
        assert_eq!(
            app.on_key(key(KeyCode::Enter)),
            Some(Outgoing::Send(TuiMsg::SelectBook {
                book_id: "work".into()
            }))
        );
        app.on_agent_msg(AgentMsg::BookSelected {
            book_id: "work".into(),
            name: "Business".into(),
        });
        assert!(app.entries.is_empty());
        app.entries.push(Entry::Agent("business answer".into()));
        app.on_key(ctrl('r'));
        app.on_agent_msg(AgentMsg::BookSelected {
            book_id: "default".into(),
            name: "Personal".into(),
        });
        assert_eq!(
            app.entries,
            vec![
                Entry::User("personal question".into()),
                Entry::Agent("personal answer".into())
            ]
        );
        app.on_agent_msg(AgentMsg::BookSelected {
            book_id: "work".into(),
            name: "Business".into(),
        });
        assert_eq!(
            app.entries,
            vec![Entry::System("conversation reset".into())]
        );
    }
}
