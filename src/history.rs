//! Offline, operator-selected transcript import. Source paths never come from HTTP.
use super::*;
use std::{
    fs as disk,
    io::{BufRead, Write},
    path::Path as FilePath,
};
use walkdir::WalkDir;
fn invalid() -> io::Error {
    io::Error::other("Invalid, incomplete or oversized transcript")
}
fn text(v: &Value) -> String {
    if let Some(s) = v.as_str() {
        return s.to_owned();
    }
    v.as_array()
        .into_iter()
        .flatten()
        .filter(|b| {
            matches!(
                b["type"].as_str(),
                Some("text" | "input_text" | "output_text")
            )
        })
        .filter_map(|b| b["text"].as_str())
        .collect::<Vec<_>>()
        .join("\n")
}
fn parse(provider: &str, path: &FilePath) -> io::Result<(String, Vec<Value>)> {
    if disk::symlink_metadata(path)?.len() > 128 * 1024 * 1024 {
        return Err(invalid());
    }
    let mut events = Vec::new();
    let mut fallback = Vec::new();
    let mut id = String::new();
    let mut seen = HashSet::new();
    for line in std::io::BufReader::new(disk::File::open(path)?).lines() {
        let line = line?;
        if line.trim().is_empty() {
            continue;
        }
        let v: Value = serde_json::from_str(&line)?;
        if provider == "codex" {
            let p = &v["payload"];
            match v["type"].as_str() {
                Some("session_meta") => id = p["id"].as_str().unwrap_or_default().to_owned(),
                Some("event_msg") => {
                    let role = match p["type"].as_str() {
                        Some("user_message") => "user",
                        Some("agent_message") => "assistant",
                        _ => continue,
                    };
                    if let Some(t) = p["message"].as_str() {
                        events.push(json!({"role":role,"text":t,"time":v["timestamp"]}))
                    }
                }
                Some("response_item") if p["type"] == "message" => {
                    let t = text(&p["content"]);
                    if matches!(p["role"].as_str(), Some("user" | "assistant")) && !t.is_empty() {
                        fallback.push(json!({"role":p["role"],"text":t,"time":v["timestamp"]}))
                    }
                }
                _ => (),
            }
        } else {
            if v["isSidechain"] == true
                || v["isMeta"] == true
                || !matches!(v["type"].as_str(), Some("user" | "assistant"))
            {
                continue;
            }
            if let Some(uuid) = v["uuid"].as_str()
                && !seen.insert(uuid.to_owned())
            {
                continue;
            }
            if let Some(s) = v["sessionId"].as_str() {
                if !id.is_empty() && id != s {
                    return Err(invalid());
                }
                id = s.to_owned()
            }
            let t = text(&v["message"]["content"]);
            if !t.is_empty() {
                events.push(json!({"role":v["type"],"text":t,"time":v["timestamp"]}))
            }
        }
    }
    if events.is_empty() {
        events = fallback
    } else if provider == "codex" {
        for role in ["user", "assistant"] {
            if !events.iter().any(|e| e["role"] == role) {
                events.extend(fallback.iter().filter(|e| e["role"] == role).cloned());
                events.sort_by(|a, b| a["time"].as_str().cmp(&b["time"].as_str()));
            }
        }
    }
    // Some Codex rollouts mark injected environment blocks as user messages.
    if provider == "codex" {
        events.retain(|event| {
            let t = event["text"].as_str().unwrap_or_default().trim();
            event["role"] != "user"
                || !(t.starts_with("<environment_context>")
                    && t.ends_with("</environment_context>"))
        });
    }
    if events.is_empty() || !valid(&id) {
        return Err(invalid());
    }
    Ok((format!("{provider}:{id}"), events))
}
fn write_events(p: &FilePath, events: &[Value]) -> io::Result<()> {
    let path = p.join("events");
    let mut temp = tempfile::NamedTempFile::new_in(p)?;
    let mut f = std::io::BufWriter::new(temp.as_file_mut());
    let mut offset = 0;
    for event in events {
        let line = vault::record(&path, offset, &event.to_string())?;
        f.write_all(line.as_bytes())?;
        offset += line.len() as u64;
    }
    f.flush()?;
    f.get_ref().sync_all()?;
    drop(f);
    temp.persist(path)?;
    Ok(())
}
fn archive(
    root: &FilePath,
    source: &str,
    provider: &str,
    events: Vec<Value>,
    legacy: Option<&FilePath>,
) -> io::Result<PathBuf> {
    let p = root.join(Uuid::new_v4().to_string());
    disk::create_dir(&p)?;
    disk::create_dir(p.join("files"))?;
    if let Some(path) = legacy {
        for e in &events {
            for file in e["files"].as_array().into_iter().flatten() {
                let name = file.as_str().ok_or_else(invalid)?;
                vault::attachment(&p, name)?;
                let from = path.join("files").join(name);
                if let Ok(m) = disk::symlink_metadata(&from)
                    && m.is_file()
                    && m.len() <= LIMIT as u64
                {
                    vault::save_file(&p, name, &disk::read(from)?)?
                }
            }
        }
    }
    let title = events
        .iter()
        .find(|e| e["role"] == "user")
        .and_then(|e| e["text"].as_str())
        .unwrap_or("Imported session");
    vault::save(
        &p.join("title"),
        title.chars().take(60).collect::<String>().as_bytes(),
    )?;
    write_events(&p, &events)?;
    vault::save(&p.join("archive"), source.as_bytes())?;
    vault::save(&p.join("provider"), provider.as_bytes())?;
    Ok(p)
}
pub async fn command(root: &FilePath, args: &[String]) -> io::Result<()> {
    if args == ["reset-device"] {
        return disk::remove_file(root.join("device"));
    }
    if args.len() != 3
        || args[0] != "import"
        || !matches!(args[1].as_str(), "codex" | "claude" | "legacy")
    {
        return Err(io::Error::other(
            "Usage: relay import <codex|claude|legacy> <folder> or relay reset-device",
        ));
    }
    let mut known = std::collections::HashMap::new();
    let mut updated = 0;
    for entry in disk::read_dir(root)? {
        let path = entry?.path();
        if path.join("archive").exists() && path.join("provider").exists() {
            known.insert(vault::string(&path.join("archive"))?, path);
        }
    }
    let mut added = 0;
    let mut skipped = 0;
    let mut duplicate = 0;
    let legacy = args[1] == "legacy";
    let path = FilePath::new(&args[2]);
    if !path.exists() || path.is_symlink() {
        return Err(invalid());
    }
    for entry in WalkDir::new(path)
        .follow_links(false)
        .max_depth(if legacy { 2 } else { 8 })
    {
        let entry = entry?;
        let path = entry.path();
        if !entry.file_type().is_file() {
            continue;
        }
        let (provider, source, events, old) = if legacy {
            if entry.file_name() != "events" {
                continue;
            }
            let p = path.parent().ok_or_else(invalid)?;
            let id = p.file_name().unwrap().to_string_lossy();
            if !valid(&id) || p.join("provider").is_symlink() || p.join("files").is_symlink() {
                continue;
            }
            let provider = disk::read_to_string(p.join("provider"))?;
            if !matches!(provider.as_str(), "codex" | "claude") {
                return Err(invalid());
            }
            let events = disk::read_to_string(path)?
                .lines()
                .map(serde_json::from_str)
                .collect::<Result<Vec<Value>, _>>()?;
            (provider, format!("legacy:{id}"), events, Some(p))
        } else {
            if path.extension().is_none_or(|e| e != "jsonl") {
                continue;
            }
            let Ok((id, events)) = parse(&args[1], path) else {
                skipped += 1;
                continue;
            };
            (args[1].clone(), id, events, None)
        };
        if let Some(previous) = known.get(&source) {
            if !legacy {
                let file = previous.join("events");
                let mut offset = 0;
                let mut index = 0;
                let mut consistent = true;
                for line in std::io::BufReader::new(disk::File::open(&file)?).lines() {
                    let line = line?;
                    let stored: Value =
                        serde_json::from_str(&vault::decode(&file, offset, &line)?)?;
                    if events.get(index) != Some(&stored) {
                        consistent = false;
                        break;
                    }
                    index += 1;
                    offset += line.len() as u64 + 1;
                }
                if !consistent {
                    skipped += 1;
                    continue;
                }
                if index < events.len() {
                    write_events(previous, &events)?;
                    updated += 1;
                    continue;
                }
            }
            duplicate += 1;
            continue;
        }
        let p = archive(root, &source, &provider, events, old)?;
        known.insert(source, p);
        added += 1;
    }
    println!(
        "Imported {added}, already present {duplicate}, updated {updated}, unsupported or incomplete {skipped}"
    );
    Ok(())
}
pub async fn fork(State(s): State<App>, Path(id): Path<String>) -> Result<String, Code> {
    let p = dir(&s, &id)?;
    if !p.join("archive").exists() {
        return Err(Code::BAD_REQUEST);
    }
    let path = p.join("events");
    let mut context = std::collections::VecDeque::new();
    let mut size = 0;
    let mut offset = 0;
    for line in std::io::BufReader::new(disk::File::open(&path).map_err(err)?).lines() {
        let line = line.map_err(err)?;
        let data = vault::decode(&path, offset, &line).map_err(err)?;
        offset += line.len() as u64 + 1;
        let e: Value = serde_json::from_str(&data).map_err(|_| Code::INTERNAL_SERVER_ERROR)?;
        let Some(text) = e["text"].as_str() else {
            continue;
        };
        if !matches!(e["role"].as_str(), Some("user" | "assistant" | "delta")) {
            continue;
        }
        let msg = json!({"role":e["role"],"text":text}).to_string();
        size += msg.len() + 1;
        context.push_back(msg);
        while size > 48000 {
            size -= context.pop_front().unwrap().len() + 1;
        }
    }
    if context.is_empty() {
        return Err(Code::PAYLOAD_TOO_LARGE);
    }
    let next = create(
        State(s.clone()),
        vault::string(&p.join("provider")).map_err(err)?,
    )
    .await?;
    let dest = dir(&s, &next)?;
    let data = format!("[{}]", context.into_iter().collect::<Vec<_>>().join(","));
    vault::save(&dest.join("context"), data.as_bytes()).map_err(err)?;
    append(&dest,json!({"role":"activity","text":"Next prompt includes up to 48 KB of recent imported conversation text. No files or original project access."})).await.map_err(err)?;
    s.listing.invalidate();
    Ok(next)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn old_codex_response_items_and_contemporary_duplicates() {
        let mut file = tempfile::NamedTempFile::new().unwrap();
        let id = Uuid::new_v4();
        for event in [
            json!({"type":"session_meta","payload":{"id":id.to_string()}}),
            json!({"type":"response_item","payload":{"type":"message","role":"user","content":[{"type":"input_text","text":"Question"}]}}),
            json!({"type":"response_item","payload":{"type":"message","role":"assistant","content":[{"type":"output_text","text":"Reply"}]}}),
        ] {
            writeln!(file, "{event}").unwrap()
        }
        let (_, events) = parse("codex", file.path()).unwrap();
        assert_eq!(events.len(), 2);
        assert_eq!(events[1]["text"], "Reply");
        for (kind, t) in [("user_message", "Question"), ("agent_message", "Reply")] {
            writeln!(
                file,
                "{}",
                json!({"type":"event_msg","payload":{"type":kind,"message":t}})
            )
            .unwrap();
        }
        assert_eq!(parse("codex", file.path()).unwrap().1, events);
    }
    #[test]
    fn claude_import_includes_only_visible_text() {
        let mut file = tempfile::NamedTempFile::new().unwrap();
        let event = json!({"type":"assistant","sessionId":Uuid::new_v4().to_string(),"uuid":"turn","message":{"content":[{"type":"thinking","thinking":"omitted"},{"type":"tool_use","input":"omitted"},{"type":"text","text":"Hi"}]}});
        for _ in 0..2 {
            writeln!(file, "{event}").unwrap()
        }
        let (_, events) = parse("claude", file.path()).unwrap();
        assert_eq!(events.len(), 1);
        assert_eq!(events[0]["text"], "Hi");
    }
}
