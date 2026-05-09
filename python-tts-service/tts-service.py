from flask import Flask, request, jsonify
from flasgger import Swagger, swag_from
import pyttsx3
import os
import re
from pydub import AudioSegment
import shutil
import uuid
import logging
from datetime import datetime
import time

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Swagger configuration
swagger_config = {
    "headers": [],
    "specs": [{"endpoint": 'apispec', "route": '/apispec.json', "rule_filter": lambda rule: True, "model_filter": lambda tag: True}],
    "static_url_path": "/flasgger_static",
    "swagger_ui": True,
    "specs_route": "/docs"
}

swagger_template = {
    "swagger": "2.0",
    "info": {
        "title": "Self-Hosted TTS Service",
        "description": "Text-to-Speech using pyttsx3 (offline, no rate limits)",
        "version": "2.0.0"
    },
    "host": "localhost:5000",
    "basePath": "/",
    "schemes": ["http"]
}

swagger = Swagger(app, config=swagger_config, template=swagger_template)

# Configuration
OUTPUT_DIR = os.getenv("AUDIO_TEMP_DIR", "../shared_data/audio_files2")
COMBINED_DIR = os.getenv("AUDIO_OUTPUT_DIR", "../shared_data/combined_audio")

os.makedirs(OUTPUT_DIR, exist_ok=True)
os.makedirs(COMBINED_DIR, exist_ok=True)

# Constants
MAX_FILENAME_LENGTH = 50
MAX_TEXT_LENGTH = 5000
MAX_CHUNKS_PER_REQUEST = 100

def sanitize_filename(text):
    """Sanitize text to create a valid filename."""
    if not text:
        return "unnamed"
    text = re.sub(r'[^\w\s-]', '', text).strip()
    text = re.sub(r'[-\s]+', '_', text)
    return text[:MAX_FILENAME_LENGTH]

def create_session_directory():
    """Create unique directory for each request."""
    session_id = str(uuid.uuid4())
    session_dir = os.path.join(OUTPUT_DIR, session_id)
    os.makedirs(session_dir, exist_ok=True)
    logger.info(f"Created session directory: {session_id}")
    return session_dir, session_id

def cleanup_old_sessions(max_age_hours=24):
    """Clean up old session directories."""
    try:
        current_time = datetime.now().timestamp()
        cleaned_count = 0
        for item in os.listdir(OUTPUT_DIR):
            item_path = os.path.join(OUTPUT_DIR, item)
            if os.path.isdir(item_path):
                try:
                    dir_age = current_time - os.path.getctime(item_path)
                    if dir_age > (max_age_hours * 3600):
                        shutil.rmtree(item_path)
                        cleaned_count += 1
                except Exception as e:
                    logger.warning(f"Could not clean up {item}: {str(e)}")
        if cleaned_count > 0:
            logger.info(f"Cleaned up {cleaned_count} old session directories")
    except Exception as e:
        logger.error(f"Error during cleanup: {str(e)}")

def generate_audio_pyttsx3(text, output_file):
    """Generate audio using pyttsx3, converting WAV to MP3."""
    temp_wav = None
    
    try:
        # pyttsx3 saves as WAV, we'll convert to MP3
        temp_wav = output_file.replace('.mp3', '_temp.wav')
        
        # Create new engine instance for each generation
        engine = pyttsx3.init()
        
        # Configure engine
        engine.setProperty('rate', 175)      # Speed
        engine.setProperty('volume', 1.0)    # Mute to prevent playback
        
        # Save to WAV file
        engine.save_to_file(text, temp_wav)
        engine.runAndWait()
        
        # Clean up engine
        try:
            engine.stop()
        except:
            pass
        
        # Small delay to ensure file is written
        time.sleep(0.1)
        
        # Check if WAV was created
        if not os.path.exists(temp_wav):
            raise Exception(f"WAV file not created: {temp_wav}")
        
        # Check if file has content
        if os.path.getsize(temp_wav) == 0:
            raise Exception("WAV file is empty")
        
        # Convert WAV to MP3 using pydub
        audio = AudioSegment.from_wav(temp_wav)
        audio.export(output_file, format="mp3", bitrate="64k")
        
        logger.debug(f"Generated audio: {os.path.basename(output_file)}")
        return True
        
    except Exception as e:
        logger.error(f"pyttsx3 TTS failed: {str(e)}")
        return False
    finally:
        # Clean up temp WAV file
        if temp_wav and os.path.exists(temp_wav):
            try:
                os.remove(temp_wav)
            except Exception as e:
                logger.warning(f"Could not remove temp file {temp_wav}: {str(e)}")

@app.route('/tts', methods=['POST'])
@swag_from({
    'tags': ['TTS'],
    'summary': 'Convert text to speech (self-hosted)',
    'description': 'Converts text to audio using offline pyttsx3 - no rate limits',
    'parameters': [{
        'name': 'body',
        'in': 'body',
        'required': True,
        'schema': {
            'type': 'object',
            'properties': {
                'text': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'example': ['Hello world', 'This is a test']
                }
            }
        }
    }],
    'responses': {
        200: {'description': 'Audio files generated successfully'},
        400: {'description': 'Invalid request'},
        500: {'description': 'Internal server error'}
    }
})
def text_to_speech():
    """Convert text to speech using self-hosted TTS."""
    try:
        cleanup_old_sessions()
        data = request.json
        
        if not data:
            return jsonify({"error": "No data provided"}), 400
        
        text_input = data.get('text', [])
        
        if isinstance(text_input, str):
            text_chunks = [text_input]
        elif isinstance(text_input, list):
            text_chunks = text_input
        else:
            return jsonify({"error": "Text must be a string or list of strings"}), 400
        
        if not text_chunks:
            return jsonify({"error": "No text provided"}), 400
        
        if len(text_chunks) > MAX_CHUNKS_PER_REQUEST:
            return jsonify({
                "error": f"Too many chunks. Maximum is {MAX_CHUNKS_PER_REQUEST}"
            }), 400
        
        # Validate chunks
        for i, text in enumerate(text_chunks):
            if not isinstance(text, str):
                return jsonify({"error": f"Chunk {i} is not a string"}), 400
            if len(text) > MAX_TEXT_LENGTH:
                return jsonify({
                    "error": f"Chunk {i} exceeds maximum length of {MAX_TEXT_LENGTH}"
                }), 400
        
        session_dir, session_id = create_session_directory()
        logger.info(f"Processing {len(text_chunks)} text chunks for session {session_id}")
        
        responses = []
        file_paths = []
        errors = []
        
        start_time = time.time()
        
        for idx, text in enumerate(text_chunks):
            try:
                if not text or not text.strip():
                    logger.warning(f"Skipping empty chunk {idx}")
                    continue
                
                file_name = f"{idx:04d}_{sanitize_filename(text)}.mp3"
                output_file = os.path.join(session_dir, file_name)
                
                # Generate audio
                chunk_start = time.time()
                success = generate_audio_pyttsx3(text.strip(), output_file)
                chunk_time = time.time() - chunk_start
                
                if not success or not os.path.exists(output_file):
                    raise Exception("Audio file was not created")
                
                relative_path = os.path.join(session_id, file_name)
                file_paths.append(relative_path)
                
                responses.append({
                    "message": "Audio generated",
                    "file_name": relative_path,
                    "index": idx,
                    "generation_time_seconds": round(chunk_time, 2)
                })
                
                # Progress logging
                if (idx + 1) % 10 == 0 or idx + 1 == len(text_chunks):
                    elapsed = time.time() - start_time
                    avg_time = elapsed / (idx + 1)
                    remaining = avg_time * (len(text_chunks) - idx - 1)
                    logger.info(f"Progress: {idx + 1}/{len(text_chunks)} - {elapsed:.1f}s elapsed, ~{remaining:.1f}s remaining")
                
            except Exception as e:
                error_msg = f"Error generating audio for chunk {idx}: {str(e)}"
                logger.error(error_msg)
                errors.append(error_msg)
                responses.append({"error": str(e), "index": idx})
        
        if not file_paths:
            return jsonify({
                "error": "Failed to generate any audio files",
                "details": errors
            }), 500
        
        elapsed_time = time.time() - start_time
        logger.info(f"Generated {len(file_paths)}/{len(text_chunks)} files in {elapsed_time:.1f}s")
        
        return jsonify({
            "file_paths": file_paths,
            "session_id": session_id,
            "details": responses,
            "stats": {
                "total_chunks": len(text_chunks),
                "successful": len(file_paths),
                "failed": len(errors),
                "elapsed_seconds": round(elapsed_time, 1),
                "avg_seconds_per_chunk": round(elapsed_time / len(file_paths), 2) if file_paths else 0
            }
        }), 200
        
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}", exc_info=True)
        return jsonify({"error": f"Internal server error: {str(e)}"}), 500

@app.route('/combine', methods=['POST'])
def combine_audio():
    """Combine audio files using ffmpeg directly (avoids 4GB WAV limit)."""
    import subprocess
    
    try:
        data = request.json
        
        if not data:
            return jsonify({"error": "No data provided"}), 400
        
        file_paths = data.get('file_paths', [])
        file_name = data.get('file_name', 'combined_audio')
        
        if not file_paths:
            return jsonify({"error": "No file paths provided"}), 400
        
        logger.info(f"Combining {len(file_paths)} audio files using ffmpeg")
        
        # Create file list for ffmpeg concat
        safe_filename = sanitize_filename(file_name)
        combined_file_name = f"{safe_filename}_{uuid.uuid4().hex[:8]}.mp3"
        combined_file_path = os.path.join(COMBINED_DIR, combined_file_name)
        file_list_path = os.path.join(COMBINED_DIR, f"filelist_{uuid.uuid4().hex[:8]}.txt")
        
        missing_files = []
        valid_files = []
        
        # Validate files exist and create absolute paths
        for file_path in file_paths:
            audio_file = os.path.join(OUTPUT_DIR, file_path)
            if os.path.exists(audio_file):
                # Use absolute path and escape for ffmpeg
                abs_path = os.path.abspath(audio_file)
                valid_files.append(abs_path)
            else:
                logger.warning(f"File not found: {file_path}")
                missing_files.append(file_path)
        
        if not valid_files:
            return jsonify({
                "error": "No valid audio files found",
                "missing_files": missing_files
            }), 400
        
        # Create concat file list for ffmpeg
        with open(file_list_path, 'w', encoding='utf-8') as f:
            for file_path in valid_files:
                # Escape path for ffmpeg and use forward slashes
                escaped_path = file_path.replace('\\', '/').replace("'", "'\\''")
                f.write(f"file '{escaped_path}'\n")
        
        logger.info(f"Combining {len(valid_files)} files with ffmpeg...")
        
        # Use ffmpeg to concatenate directly to MP3
        cmd = [
            'ffmpeg',
            '-f', 'concat',
            '-safe', '0',
            '-i', file_list_path,
            '-c', 'copy',  # Copy codec, no re-encoding
            '-y',  # Overwrite output file
            combined_file_path
        ]
        
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False
        )
        
        # Clean up file list
        try:
            os.remove(file_list_path)
        except:
            pass
        
        if result.returncode != 0:
            logger.error(f"ffmpeg error: {result.stderr}")
            return jsonify({
                "error": "Failed to combine audio files",
                "details": result.stderr
            }), 500
        
        # Get duration using ffmpeg
        duration_cmd = [
            'ffmpeg',
            '-i', combined_file_path,
            '-f', 'null',
            '-'
        ]
        duration_result = subprocess.run(
            duration_cmd,
            capture_output=True,
            text=True,
            check=False
        )
        
        # Parse duration from ffmpeg output
        duration_seconds = 0
        for line in duration_result.stderr.split('\n'):
            if 'Duration:' in line:
                import re
                time_match = re.search(r'Duration: (\d+):(\d+):(\d+\.\d+)', line)
                if time_match:
                    hours, minutes, seconds = time_match.groups()
                    duration_seconds = int(hours) * 3600 + int(minutes) * 60 + float(seconds)
                break
        
        logger.info(f"Successfully combined {len(valid_files)} files into {combined_file_name}")
        
        response_data = {
            "message": "Audio files combined successfully",
            "file_name": combined_file_name,
            "file_path": combined_file_path,
            "files_combined": len(valid_files),
            "total_files": len(file_paths),
            "duration_seconds": round(duration_seconds, 1)
        }
        
        if missing_files:
            response_data["warning"] = f"{len(missing_files)} files missing"
            response_data["missing_files"] = missing_files[:10]
        
        return jsonify(response_data), 200
        
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}", exc_info=True)
        return jsonify({"error": str(e)}), 500
    

@app.route('/health', methods=['GET'])
def health_check():
    """Health check."""
    return jsonify({
        "status": "healthy",
        "service": "tts-service-pyttsx3",
        "tts_engine": "pyttsx3 (self-hosted)",
        "no_rate_limits": True,
        "output_dir": OUTPUT_DIR
    }), 200

if __name__ == '__main__':
    logger.info("=" * 60)
    logger.info("Starting Self-Hosted TTS Service (pyttsx3)")
    logger.info("TTS Engine: Offline, no rate limits, unlimited usage")
    logger.info(f"Output directory: {OUTPUT_DIR}")
    logger.info(f"Swagger UI: http://localhost:5000/docs")
    logger.info("=" * 60)
    
    app.run(host='0.0.0.0', port=5000, debug=False)