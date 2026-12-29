mod mel;

use serde::Serialize;
use std::collections::HashMap;
use std::io::{self, BufReader, Read, Write};
use std::process::{Command, Stdio};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
type Options = HashMap<String, String>;

fn number(args: &Options, key: &str, default: usize, max: usize) -> Result<usize> {
    let value = args
        .get(key)
        .map(|value| value.parse())
        .transpose()?
        .unwrap_or(default);
    if !(1..=max).contains(&value) {
        return Err(format!("invalid or missing {key}").into());
    }
    Ok(value)
}

fn samples<'a>(input: impl Read + 'a, format: &'a str) -> impl Iterator<Item = Result<f32>> + 'a {
    let mut reader = BufReader::with_capacity(65536, input);
    std::iter::from_fn(move || {
        let mut bytes = [0; 4];
        match reader.read_exact(&mut bytes[..1]) {
            Err(error) if error.kind() == io::ErrorKind::UnexpectedEof => return None,
            Err(error) => return Some(Err(error.into())),
            Ok(()) => (),
        }
        Some((|| {
            let value = match format {
                "u8" => (bytes[0] as f32 - 128.) / 128.,
                "s16le" => {
                    reader.read_exact(&mut bytes[1..2])?;
                    i16::from_le_bytes([bytes[0], bytes[1]]) as f32 / 32768.
                }
                _ => {
                    reader.read_exact(&mut bytes[1..])?;
                    f32::from_le_bytes(bytes)
                }
            };
            if !value.is_finite() {
                return Err("non-finite PCM".into());
            }
            Ok(value)
        })())
    })
}

fn waveform(input: impl Read, format: &str, width: usize, limit: usize) -> Result<Vec<u8>> {
    let mut peaks = Vec::new();
    for (index, sample) in samples(input, format).enumerate() {
        if index % width == 0 && peaks.len() < limit {
            peaks.push(0u8);
        }
        let amplitude = (sample? * 128.).floor().clamp(-128., 127.).abs() as u8;
        let peak = peaks.last_mut().unwrap();
        *peak = (*peak).max(amplitude);
    }
    if peaks.is_empty() {
        return Err("empty PCM".into());
    }
    Ok(peaks)
}

#[derive(Default, Serialize)]
struct Levels {
    mid_rms: Vec<f32>,
    side_rms: Vec<f32>,
    total_rms: Vec<f32>,
    dbfs: Vec<[f32; 2]>,
    total_dbfs: Vec<f32>,
}

fn levels(input: impl Read, format: &str, window: usize) -> Result<Levels> {
    let mut result = Levels::default();
    let mut stream = samples(input, format);
    let (mut mid, mut side, mut count) = (0., 0., 0);
    let db = |power: f64| (10. * (power + 1e-12).log10()) as f32;
    while let Some(left) = stream.next() {
        let left = left? as f64;
        let right = stream.next().ok_or("incomplete stereo frame")?? as f64;
        mid += ((left + right) * 0.5).powi(2);
        side += ((left - right) * 0.5).powi(2);
        count += 1;
        if count == window {
            mid /= window as f64;
            side /= window as f64;
            result.mid_rms.push(mid.sqrt() as f32);
            result.side_rms.push(side.sqrt() as f32);
            result.total_rms.push((mid + side).sqrt() as f32);
            result.dbfs.push([db(mid), db(side)]);
            result.total_dbfs.push(db(mid + side));
            (mid, side, count) = (0., 0., 0);
        }
    }
    if count == 0 && result.dbfs.is_empty() {
        return Err("empty PCM".into());
    }
    Ok(result)
}

#[derive(Serialize)]
struct Analysis {
    engine: &'static str,
    #[serde(skip_serializing_if = "Option::is_none")]
    duration_ms: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    buckets: Option<usize>,
    #[serde(skip_serializing_if = "Option::is_none")]
    peaks: Option<Vec<u8>>,
    #[serde(flatten)]
    levels: Option<Levels>,
}

fn run() -> Result<()> {
    let mut tokens = std::env::args().skip(1);
    let mode = tokens.next().ok_or("expected subcommand")?;
    if mode == "version" {
        println!(
            "{}",
            serde_json::json!({"engine":"songcut-audio","version":env!("CARGO_PKG_VERSION"),"target":env!("BUILD_TARGET")})
        );
        return Ok(());
    }
    let peaks = matches!(mode.as_str(), "waveform" | "analyze");
    let stereo = matches!(mode.as_str(), "levels" | "analyze");
    let mel = mode == "logmel";
    if !peaks && !stereo && !mel {
        return Err("unknown subcommand".into());
    }
    let mut args = Options::new();
    while let Some(key) = tokens.next() {
        if !matches!(
            key.as_str(),
            "--input"
                | "--output"
                | "--ffmpeg"
                | "--sample-rate"
                | "--duration-ms"
                | "--buckets"
                | "--window-ms"
                | "--pcm-format"
                | "--start"
                | "--duration"
                | "--n-fft"
                | "--hop-length"
                | "--n-mels"
        ) {
            return Err(format!("unknown option {key}").into());
        }
        args.insert(key, tokens.next().ok_or("missing option value")?);
    }
    let source = args.get("--input").ok_or("missing --input")?;
    let rate = number(
        &args,
        "--sample-rate",
        if mel { 16000 } else { 8000 },
        384000,
    )?;
    let window = number(&args, "--window-ms", 100, 3600000)? * rate / 1000;
    if stereo && window == 0 {
        return Err("empty window".into());
    }
    let mut result = Analysis {
        engine: "songcut-audio",
        duration_ms: None,
        buckets: None,
        peaks: None,
        levels: None,
    };
    let mut width = 0;
    let mut limit = 0;
    if peaks {
        limit = number(&args, "--buckets", 0, usize::MAX / 1000)?;
        let duration = number(&args, "--duration-ms", 0, usize::MAX / rate)?;
        width = (duration * rate)
            .div_ceil(limit * 1000)
            .max(rate.div_ceil(20));
        result.duration_ms = Some(duration);
    }
    let mut format = args
        .get("--pcm-format")
        .map(String::as_str)
        .unwrap_or(if mel { "f32le" } else { "s16le" });
    if !matches!(format, "s16le" | "f32le" | "u8") {
        return Err("invalid PCM format".into());
    }
    let mut destination = mel.then(|| mel::Output::create(&args)).transpose()?;
    let mut child = None;
    let mut mono = None;
    let input: Box<dyn Read> = if source == "-" {
        if peaks && stereo {
            return Err("analyze requires a file".into());
        }
        Box::new(io::stdin().lock())
    } else {
        format = if stereo {
            "s16le"
        } else if mel {
            "f32le"
        } else {
            "u8"
        };
        let mut command = Command::new(args.get("--ffmpeg").map_or("ffmpeg", String::as_str));
        command.args(["-nostdin", "-v", "quiet"]);
        if let Some(start) = args.get("--start") {
            command.args(["-ss", start]);
        }
        command.args(["-i", source]);
        let rate = rate.to_string();
        let mut output = |channels: &str, encoding: &str, pipe: &str| {
            if let Some(duration) = args.get("--duration") {
                command.args(["-t", duration]);
            }
            command.args([
                "-map", "0:a:0", "-ac", channels, "-ar", &rate, "-f", encoding, pipe,
            ]);
        };
        output(if stereo { "2" } else { "1" }, format, "pipe:1");
        if peaks && stereo {
            output("1", "u8", "pipe:2");
        }
        let mut process = command
            .stdout(Stdio::piped())
            .stderr(if peaks && stereo {
                Stdio::piped()
            } else {
                Stdio::null()
            })
            .spawn()?;
        if let Some(pipe) = process.stderr.take() {
            mono = Some(std::thread::spawn(move || {
                waveform(pipe, "u8", width, limit)
            }));
        }
        let pipe = process.stdout.take().unwrap();
        child = Some(process);
        Box::new(pipe)
    };
    let computed = if let Some(output) = &mut destination {
        mel::extract(samples(input, format), &args, rate, output)
    } else if stereo {
        levels(input, format, window).map(|data| result.levels = Some(data))
    } else {
        waveform(input, format, width, limit).map(|data| result.peaks = Some(data))
    };
    if let Some(mut process) = child {
        if computed.is_err() {
            let _ = process.kill();
        }
        let status = process.wait()?;
        if let Some(handle) = mono {
            result.peaks = Some(handle.join().map_err(|_| "waveform thread failed")??);
        }
        if computed.is_ok() && !status.success() {
            return Err("FFmpeg decode failed".into());
        }
    }
    computed?;
    if let Some(output) = destination {
        output.publish()?;
    } else {
        result.buckets = result.peaks.as_ref().map(Vec::len);
        let mut stdout = io::BufWriter::new(io::stdout().lock());
        serde_json::to_writer(&mut stdout, &result)?;
        stdout.flush()?;
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("songcut-audio: {error}");
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn partial_peak_and_full_scale() {
        assert_eq!(
            waveform(&[0, 128, 255][..], "u8", 2, 2).unwrap(),
            [128, 127]
        );
        assert!(waveform(&[0][..], "s16le", 1, 1).is_err());
    }
    #[test]
    fn incomplete_windows_are_not_padded() {
        let data = levels(&[0; 12][..], "s16le", 2).unwrap();
        assert_eq!(data.dbfs, [[-120., -120.]]);
        assert!(levels(&[0; 2][..], "s16le", 1).is_err());
    }
}
