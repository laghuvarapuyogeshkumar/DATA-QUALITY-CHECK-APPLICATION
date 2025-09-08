import os
import re
import json
import pandas as pd
import datetime
from flask import Flask, request, jsonify, render_template, send_from_directory
from werkzeug.utils import secure_filename
from sqlalchemy import create_engine, text

# Config
UPLOAD_FOLDER = 'uploads'
PROCESSED_FOLDER = 'processed'
ALLOWED_EXTENSIONS = {'csv', 'xlsx', 'xls'}
DATABASE_URI = 'postgresql://postgres:postgres@localhost:5432/DQCA'

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(PROCESSED_FOLDER, exist_ok=True)

# Flask setup
app = Flask(__name__)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['PROCESSED_FOLDER'] = PROCESSED_FOLDER

# SQLAlchemy engine
engine = create_engine(DATABASE_URI)

# Expected data types
EXPECTED_TYPES = {
    "ID": int,
    "Name": str,
    "Age": int,
    "Email": str,
    "Salary": float
}

# Ensure table exists
def ensure_table():
    with engine.connect() as conn:
        conn.execute(text('''
            CREATE TABLE IF NOT EXISTS all_good_data (
                id SERIAL PRIMARY KEY,
                file_name TEXT,
                data JSONB,
                upload_time TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        '''))
        conn.commit()

ensure_table()

# Helpers
def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

def sanitize_text(text, col=None):
    if pd.isnull(text):
        return text
    cleaned = ' '.join(str(text).split())
    if col == "Name":
        cleaned = re.sub(r'[^A-Za-z0-9\s\-.]', '', cleaned)
    elif col == "Email":
        cleaned = re.sub(r'[^A-Za-z0-9@._\-]', '', cleaned)
    return cleaned

@app.route('/')
def home():
    return render_template('index.html')

@app.route('/check_data_quality', methods=['POST'])
def check_data_quality():
    if 'file' not in request.files:
        return jsonify({"error": "No file part in the request."}), 400

    file = request.files['file']
    if file.filename == '':
        return jsonify({"error": "No selected file."}), 400

    if file and allowed_file(file.filename):
        filename = secure_filename(file.filename)
        file_path = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        file.save(file_path)

        try:
            ext = filename.rsplit('.', 1)[1].lower()

            if ext == 'csv':
                df = pd.read_csv(file_path)
            elif ext in ['xlsx', 'xls']:
                df = pd.read_excel(file_path)
            else:
                return jsonify({"error": "Unsupported file format."}), 400

        except Exception as e:
            return jsonify({"error": f"Failed to read the file: {str(e)}"}), 500

        # Clean string columns
        for col in df.select_dtypes(include=['object']).columns:
            df[col] = df[col].apply(lambda x: ' '.join(str(x).split()) if pd.notnull(x) else x)
            if col in ["Name", "Email"]:
                df[col] = df[col].apply(lambda x: sanitize_text(x, col=col) if pd.notnull(x) else x)

        null_values = df.isnull().sum().to_dict()
        null_values = {k: int(v) for k, v in null_values.items() if v > 0}
        duplicate_rows = int(df.duplicated().sum())

        bad_data = df[df.isnull().any(axis=1)].copy()
        good_data = df.drop(bad_data.index)

        for col, dtype in EXPECTED_TYPES.items():
            if col in df.columns:
                def is_valid(x):
                    try:
                        if dtype in [int, float]:
                            dtype(x)
                        elif dtype is str and not isinstance(x, str):
                            return False
                        return True
                    except:
                        return False

                invalid_rows = good_data[~good_data[col].apply(is_valid)].copy()
                if not invalid_rows.empty:
                    bad_data = pd.concat([bad_data, invalid_rows])
                    good_data = good_data.drop(invalid_rows.index)

        bad_data = bad_data.drop_duplicates()

        good_file = f"good_data_{filename}.csv"
        bad_file = f"bad_data_{filename}.csv"

        good_path = os.path.join(app.config['PROCESSED_FOLDER'], good_file)
        bad_path = os.path.join(app.config['PROCESSED_FOLDER'], bad_file)

        good_data.to_csv(good_path, index=False)
        bad_data.to_csv(bad_path, index=False)

        # Store good data rows as JSON into DB
        json_data = good_data.to_dict(orient='records')
        insert_rows = [
            {
                "file_name": filename,
                "data": json.dumps(row),
                "upload_time": datetime.datetime.now()
            }
            for row in json_data
        ]
        pd.DataFrame(insert_rows).to_sql('all_good_data', engine, if_exists='append', index=False)

        return jsonify({
            "file_name": filename,
            "null_values": null_values,
            "duplicate_rows": duplicate_rows,
            "good_data_file": good_file,
            "bad_data_file": bad_file,
            "rows_inserted": len(json_data),
            "message": "Data quality check completed and good data stored in PostgreSQL."
        })

    return jsonify({"error": "Invalid file type. Only CSV, XLSX, or XLS files are allowed."}), 400

@app.route('/processed/<filename>')
def download_file(filename):
    return send_from_directory(app.config['PROCESSED_FOLDER'], filename, as_attachment=True)

if __name__ == '__main__':
    app.run(debug=True)
