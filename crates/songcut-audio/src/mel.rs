use super::{number, Options, Result};
use std::f64::consts::TAU;
use std::fs::{self, File};
use std::io::{BufWriter, Seek, Write};
use std::path::{Path, PathBuf};

pub struct Output {
    temp: PathBuf,
    destination: PathBuf,
    writer: BufWriter<File>,
}

impl Output {
    pub fn create(args: &Options) -> Result<Self> {
        let destination = Path::new(args.get("--output").ok_or("missing --output")?);
        if destination.try_exists()? {
            return Err("output already exists".into());
        }
        let temp = destination.with_file_name(format!(
            ".songcut-{}-{}.tmp",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)?
                .as_nanos()
        ));
        let writer = BufWriter::new(File::create_new(&temp)?);
        Ok(Self {
            temp,
            destination: destination.to_owned(),
            writer,
        })
    }

    pub fn publish(self) -> Result<()> {
        fs::hard_link(&self.temp, &self.destination)?;
        Ok(())
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.temp);
    }
}

type Complex = (f64, f64);

fn fft(data: &mut [Complex], roots: &[Complex]) {
    let mut size = 2;
    while size <= data.len() {
        let stride = data.len() / size;
        for chunk in data.chunks_exact_mut(size) {
            let (even, odd) = chunk.split_at_mut(size / 2);
            for (index, (left, right)) in even.iter_mut().zip(odd).enumerate() {
                let (cos, sin) = roots[index * stride];
                let real = right.0 * cos - right.1 * sin;
                let imag = right.0 * sin + right.1 * cos;
                *right = (left.0 - real, left.1 - imag);
                *left = (left.0 + real, left.1 + imag);
            }
        }
        size *= 2;
    }
}

// AutoSlicer features.py: torchaudio HTK triangles, no Slaney area normalization,
// periodic Hann, unnormalized one-sided power, natural log after adding 1e-5.
fn filters(rate: usize, size: usize, bands: usize) -> Vec<Vec<(usize, f64)>> {
    let mel = |hz: f64| 2595. * (1. + hz / 700.).log10();
    let low = mel(20.);
    let high = mel(8000.min(rate / 2) as f64);
    let edges: Vec<_> = (0..bands + 2)
        .map(|index| {
            let point = low + (high - low) * index as f64 / (bands + 1) as f64;
            700. * (10f64.powf(point / 2595.) - 1.)
        })
        .collect();
    let step = rate as f64 / size as f64;
    edges
        .windows(3)
        .map(|edge| {
            let first = (edge[0] / step).ceil() as usize;
            let last = ((edge[2] / step).floor() as usize).min(size / 2);
            (first..=last)
                .map(|bin| {
                    let hz = bin as f64 * step;
                    let up = (hz - edge[0]) / (edge[1] - edge[0]);
                    let down = (edge[2] - hz) / (edge[2] - edge[1]);
                    (bin, up.min(down).max(0.))
                })
                .collect()
        })
        .collect()
}

fn header(out: &mut impl Write, bands: usize, frames: usize) -> Result<()> {
    let metadata =
        format!("{{'descr': '<f4', 'fortran_order': True, 'shape': ({bands}, {frames}), }}");
    out.write_all(b"\x93NUMPY\x01\x00\x76\x00")?;
    writeln!(out, "{metadata:<117}")?;
    Ok(())
}

pub fn extract(
    mut stream: impl Iterator<Item = Result<f32>>,
    args: &Options,
    rate: usize,
    output: &mut Output,
) -> Result<()> {
    let size = number(args, "--n-fft", 1024, 65536)?;
    let bands = number(args, "--n-mels", 80, 4096)?;
    let hop = number(args, "--hop-length", 320, usize::MAX / 2)?;
    if size < 2 || !size.is_power_of_two() || rate <= 40 {
        return Err("expected power-of-two FFT and Nyquist > 20 Hz".into());
    }
    let npy = output
        .destination
        .extension()
        .is_some_and(|ext| ext == "npy");
    let out = &mut output.writer;
    if npy {
        header(out, bands, 0)?;
    }
    let half = size / 2;
    let bank = filters(rate, size, bands);
    let angle = |index| TAU * index as f64 / size as f64;
    let roots: Vec<_> = (0..half)
        .map(|index| (angle(index).cos(), -angle(index).sin()))
        .collect();
    let window: Vec<_> = (0..size)
        .map(|index| {
            (
                index.reverse_bits() >> (usize::BITS - size.ilog2()),
                0.5 - 0.5 * angle(index).cos(),
            )
        })
        .collect();
    let mut ring = vec![0.; size + 1];
    let mut data = vec![(0., 0.); size];
    let mut power = vec![0.; half + 1];
    let mut length = 0usize;
    let mut frames = 0;
    loop {
        let center = frames * hop;
        while length <= center + half {
            let Some(sample) = stream.next() else { break };
            ring[length % (size + 1)] = sample? as f64;
            length += 1;
        }
        if length <= half {
            return Err("PCM too short for reflect padding".into());
        }
        if center > length {
            break;
        }
        for (index, &(reversed, weight)) in window.iter().enumerate() {
            let position = (center + index).abs_diff(half);
            let reflected = if position >= length {
                2 * length - 2 - position
            } else {
                position
            };
            data[reversed] = (ring[reflected % (size + 1)] * weight, 0.);
        }
        fft(&mut data, &roots);
        for (value, &(real, imag)) in power.iter_mut().zip(&data) {
            *value = real * real + imag * imag;
        }
        for filter in &bank {
            let energy: f64 = filter
                .iter()
                .map(|&(bin, weight)| power[bin] * weight)
                .sum();
            out.write_all(&((energy + 1e-5).ln() as f32).to_le_bytes())?;
        }
        frames += 1;
    }
    if npy {
        out.rewind()?;
        header(out, bands, frames)?;
    }
    out.flush()?;
    Ok(())
}
