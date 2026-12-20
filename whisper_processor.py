import subprocess
import sys
import os
from core.globals import WHISPER_MODELS_DIRECTORY
import wave

#Whisper.cpp processor (ANE CoreML, Metal)

def pad_wav_to_min_duration(wav_file, min_duration=1.2):
    with wave.open(wav_file, "rb") as wf:
        params = wf.getparams()
        frames = wf.readframes(wf.getnframes())

    current_duration = params.nframes / params.framerate
    if current_duration >= min_duration:
        return wav_file

    target_frames = int(min_duration * params.framerate)
    current_frames = params.nframes

    silence_frames = target_frames - current_frames

    silence = b"\x00" * silence_frames * params.nchannels * params.sampwidth

    with wave.open(wav_file, "wb") as wf:
        wf.setparams(params)
        wf.writeframes(frames + silence)

    #print(f"WAV padded: {current_duration:.3f}s -> {min_duration:.3f}s")

    return wav_file

def process_audio(wav_file, model_name="base.en"):
    """
    Processes an audio file using a specified model and returns the processed string.

    :param wav_file: Path to the WAV file
    :param model_name: Name of the model to use
    :return: Processed string output from the audio processing
    :raises: Exception if an error occurs during processing
    """

    model = rf"{WHISPER_MODELS_DIRECTORY}/whisper.cpp/models/ggml-{model_name}.bin"
    # Check if the file exists
    if not os.path.exists(model):
        raise FileNotFoundError(f"Model file not found: {model} \n\nDownload a model with this command:\n\n> bash ./models/download-ggml-model.sh {model_name}\n\n")

    if not os.path.exists(wav_file):
        raise FileNotFoundError(f"WAV file not found: {wav_file}")
    lang = "ru"
    full_command = rf'"{WHISPER_MODELS_DIRECTORY}/whisper.cpp/build/bin/whisper-cli" \
-m "{model}" \
-f "{wav_file}" \
-l {lang} \
-np \
-nt \
-tp 0 \
-t 4 \
--max-context 0 \
-nth 0.60 '
    
    # Execute the command
    process = subprocess.Popen(full_command, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    # Get the output and error (if any)
    output, error = process.communicate()
    '''
    if error:
        raise Exception(f"Error processing audio: {error.decode('utf-8')}")
    '''
    # Process and return the output string
    decoded_str = output.decode('utf-8').strip()
    processed_str = decoded_str.replace('[BLANK_AUDIO]', '').strip()

    return processed_str

def main():
    if len(sys.argv) >= 2:
        wav_file = sys.argv[1]
        model_name = sys.argv[2] if len(sys.argv) == 3 else "base.en"
        try:
            result = process_audio(wav_file, model_name)
            print(result)
        except Exception as e:
            print(f"Error: {e}")
    else:
        print("Usage: python whisper_processor.py <wav_file> [<model_name>]")

if __name__ == "__main__":
    main()
