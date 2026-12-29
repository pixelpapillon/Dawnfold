use std::io::{self, Read, Write};

use portable_title_group::{decode_request, encode_response, group_stories};

fn run() -> Result<(), Box<dyn std::error::Error>> {
    let mut input = Vec::new();
    io::stdin().lock().read_to_end(&mut input)?;
    let stories = decode_request(&input)?;
    let groups = group_stories(&stories);
    let output = encode_response(&groups)?;
    let mut stdout = io::stdout().lock();
    stdout.write_all(&output)?;
    stdout.flush()?;
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        let _ = writeln!(io::stderr(), "portable-title-group: {}", error);
        std::process::exit(2);
    }
}
