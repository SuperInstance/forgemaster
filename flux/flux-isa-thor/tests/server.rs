use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::process::{Child, Command, Stdio};
use std::time::Duration;

struct Server(Child, u16);
impl Drop for Server {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn spawn(host: &str, token: Option<&str>) -> Server {
    let port = TcpListener::bind("127.0.0.1:0")
        .unwrap()
        .local_addr()
        .unwrap()
        .port();
    let mut c = Command::new(env!("CARGO_BIN_EXE_flux-isa-thor"));
    c.env_remove("THOR_TOKEN")
        .env("THOR_PLATO_URL", "http://127.0.0.1:1")
        .env("THOR_LISTEN_ADDR", format!("{host}:{port}"))
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    if let Some(t) = token {
        c.env("THOR_TOKEN", t);
    }
    Server(c.spawn().unwrap(), port)
}

fn start(token: Option<&str>) -> Server {
    let s = spawn("127.0.0.1", token);
    for _ in 0..100 {
        if TcpStream::connect(("127.0.0.1", s.1)).is_ok() {
            return s;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("server did not start");
}

fn post(s: &Server, path: &str, extra: &str, body: &str) -> String {
    let mut c = TcpStream::connect(("127.0.0.1", s.1)).unwrap();
    c.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
    write!(c, "POST {path} HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n{extra}Content-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).unwrap();
    let mut out = Vec::new();
    let _ = c.read_to_end(&mut out);
    String::from_utf8_lossy(&out).into_owned()
}

#[test]
fn verify_and_compile_say_they_are_not_implemented() {
    let s = start(None);
    let out = post(&s, "/verify", "", r#"{"claim":1,"evidence":[1]}"#);
    assert!(out.starts_with("HTTP/1.1 501"), "{out}");
    let out = post(&s, "/compile", "", r#"{"spec":{}}"#);
    assert!(out.starts_with("HTTP/1.1 501"), "{out}");
}

#[test]
fn other_addresses_need_a_long_token() {
    for token in [None, Some("short")] {
        let mut s = spawn("0.0.0.0", token);
        std::thread::sleep(Duration::from_secs(1));
        let status = s.0.try_wait().unwrap();
        assert!(status.is_some_and(|x| !x.success()), "{token:?}");
    }
}

#[test]
fn the_token_is_asked_for_when_set() {
    let s = start(Some("0123456789abcdef"));
    let body = r#"{"bytecode":[69]}"#;
    assert!(post(&s, "/execute", "", body).starts_with("HTTP/1.1 401"));
    let auth = "Authorization: Bearer 0123456789abcdef\r\n";
    assert!(post(&s, "/execute", auth, body).starts_with("HTTP/1.1 200"));
}
