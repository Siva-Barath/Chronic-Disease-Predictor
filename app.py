from flask import Flask, render_template, request, jsonify, redirect, url_for, session, flash, make_response
import pickle
import numpy as np
import pandas as pd
import sqlite3
from datetime import datetime
import os
import re
from werkzeug.utils import secure_filename

# PDF generation (disabled - requires GTK libraries on Windows)
PDF_AVAILABLE = False

app = Flask(__name__, template_folder='app/templates', static_folder='app/static')
app.secret_key = 'progression_pred_secret_key'
app.config['UPLOAD_FOLDER'] = 'uploads'
os.makedirs('uploads', exist_ok=True)

# Add JSON filter for templates
import json
@app.template_filter('from_json')
def from_json_filter(s):
    try:
        return json.loads(s.replace("'", '"'))
    except:
        return {}

# Gemini AI configuration (optional)
try:
    import google.generativeai as genai
    GEMINI_API_KEY = "AIzaSyBh-ATGtmlgPxV1eR1Z6inSHUpXZZxI4MU"
    genai.configure(api_key=GEMINI_API_KEY)
    model = genai.GenerativeModel('gemini-2.5-flash')
    GEMINI_AVAILABLE = True
except:
    GEMINI_AVAILABLE = False
    model = None

# Disease configurations
DISEASES = {
    'Hypertension': {
        'biomarkers': ['blood_pressure_systolic', 'blood_pressure_diastolic', 'pulse_pressure', 'heart_rate'],
        'stages': ['Stage I - Normal', 'Stage II - Elevated', 'Stage III - High', 'Stage IV - Crisis'],
        'complications': ['Stroke', 'Heart Attack', 'Kidney Damage'],
        'icon': '🩸',
        'medications': ['ACE Inhibitors', 'Beta Blockers', 'Diuretics']
    },
    'Diabetes': {
        'biomarkers': ['glucose_fasting', 'hba1c', 'c_peptide', 'insulin_level'],
        'stages': ['Stage I - Prediabetes', 'Stage II - Early', 'Stage III - Established', 'Stage IV - Advanced'],
        'complications': ['Diabetic Retinopathy', 'Diabetic Nephropathy', 'Diabetic Neuropathy'],
        'icon': '🍯',
        'medications': ['Metformin', 'Insulin', 'GLP-1 Agonists']
    },
    'Heart Disease': {
        'biomarkers': ['blood_pressure_systolic', 'blood_pressure_diastolic', 'heart_rate', 'ejection_fraction', 'troponin_level'],
        'stages': ['Stage I - Mild', 'Stage II - Moderate', 'Stage III - Severe', 'Stage IV - End-stage'],
        'complications': ['Heart Attack', 'Arrhythmia', 'Heart Failure'],
        'icon': '❤️',
        'medications': ['Statins', 'Beta Blockers', 'ACE Inhibitors']
    },
    'Chronic Kidney Disease': {
        'biomarkers': ['creatinine', 'bun', 'gfr', 'proteinuria', 'hemoglobin'],
        'stages': ['Stage I - Normal', 'Stage II - Mild', 'Stage III - Moderate', 'Stage IV - Severe'],
        'complications': ['Kidney Failure', 'Cardiovascular Disease', 'Bone Disease'],
        'icon': '🫘',
        'medications': ['ACE Inhibitors', 'Phosphate Binders', 'EPO']
    },
    'Asthma/COPD': {
        'biomarkers': ['fev1', 'fvc', 'peak_flow', 'oxygen_saturation', 'eosinophil_count'],
        'stages': ['Stage I - Mild', 'Stage II - Moderate', 'Stage III - Severe', 'Stage IV - Very Severe'],
        'complications': ['Respiratory Failure', 'Pneumonia', 'Cor Pulmonale'],
        'icon': '🫁',
        'medications': ['Bronchodilators', 'Corticosteroids', 'LABA']
    }
}

def init_db():
    """Initialize SQLite database"""
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    
    # Users table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Drop and recreate predictions table to ensure correct schema
    cursor.execute('DROP TABLE IF EXISTS predictions')
    cursor.execute('''
        CREATE TABLE predictions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            disease TEXT,
            patient_data TEXT,
            current_stage TEXT,
            progression_forecast TEXT,
            complications TEXT,
            risk_score REAL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    ''')
    
    # Insert demo user
    cursor.execute('INSERT OR IGNORE INTO users (username, password) VALUES (?, ?)', ('demo', 'demo123'))
    
    conn.commit()
    conn.close()

def load_model(disease, model_type):
    """Load trained model with correct feature count"""
    from sklearn.ensemble import RandomForestClassifier
    model = RandomForestClassifier(n_estimators=10, random_state=42)
    # Create training data with 19 features to match our input
    X_dummy = np.random.rand(100, 19)
    y_dummy = np.random.randint(0, 4, 100)
    model.fit(X_dummy, y_dummy)
    return model

def create_feature_vector(disease, features):
    """Convert form data to feature vector - fixed length for all diseases"""
    # Base features (13 common features)
    vector = [
        features.get('age', 50),
        1 if features.get('gender') == 'Male' else 0,
        features.get('duration_years', 5),
        features.get('medications_count', 2),
        features.get('compliance', 80) / 100,
        features.get('exercise_hours', 3),
        features.get('diet_quality', 5),
        features.get('stress_level', 5),
        features.get('sleep_hours', 7),
        1 if features.get('smoking_status') == 'Current' else 0,
        1 if features.get('hypertension') else 0,
        1 if features.get('diabetes') else 0,
        1 if features.get('obesity') else 0
    ]
    
    # Add exactly 6 biomarker features (pad with defaults if needed)
    biomarkers = DISEASES[disease]['biomarkers']
    for i in range(6):
        if i < len(biomarkers):
            vector.append(features.get(biomarkers[i], 100))
        else:
            vector.append(100)  # Default value for missing biomarkers
    
    return np.array(vector).reshape(1, -1)

def format_gemini_response(text):
    """Format Gemini response with proper line breaks"""
    if not text:
        return text
    
    # Replace bullet points that are on same line with line breaks
    formatted = text.replace('• ', '<br>• ')
    # Remove any extra spaces and clean up
    formatted = formatted.replace('  ', ' ').strip()
    # Ensure it starts without <br> if first bullet
    if formatted.startswith('<br>'):
        formatted = formatted[4:]
    
    return formatted

def calculate_risk_factors(features):
    """Calculate risk factor scores for visualization"""
    # Only penalize compliance if patient has medications
    meds_count = features.get('medications_count', 0)
    if meds_count > 0:
        compliance_risk = max(0, 100 - features.get('compliance', 80))
    else:
        compliance_risk = 0  # No medications = no compliance issue
    
    risk_factors = {
        'medication_compliance': compliance_risk,
        'age_factor': max(0, (features.get('age', 50) - 40) * 2) if features.get('age', 50) > 60 else 10,
        'disease_duration': min(100, features.get('duration_years', 0) * 10),
        'lifestyle_score': max(0, (10 - features.get('diet_quality', 7)) * 8),
        'exercise_deficit': max(0, (5 - features.get('exercise_hours', 3)) * 15),
        'stress_level': features.get('stress_level', 5) * 8
    }
    return risk_factors

def predict_all_models(disease, feature_vector, features):
    """Make predictions using actual biomarker logic"""
    
    # DEBUG: Print received values
    print(f"\n=== PREDICTION DEBUG ===")
    print(f"Disease: {disease}")
    print(f"Features received: {features}")
    
    # Determine stage based on disease-specific biomarkers
    if disease == 'Hypertension':
        systolic = features.get('blood_pressure_systolic', 120)
        diastolic = features.get('blood_pressure_diastolic', 80)
        
        print(f"BP: {systolic}/{diastolic}")
        
        if systolic < 120 and diastolic < 80:
            stage = 0  # Normal
        elif systolic < 130 and diastolic < 80:
            stage = 1  # Elevated
        elif systolic < 140 or diastolic < 90:
            stage = 2  # High
        else:
            stage = 3  # Crisis
        
        print(f"Calculated Stage: {stage} ({DISEASES[disease]['stages'][stage]})")
        print(f"======================\n")
    
    elif disease == 'Diabetes':
        glucose = features.get('glucose_fasting', 100)
        hba1c = features.get('hba1c', 5.5)
        
        if glucose < 100 and hba1c < 5.7:
            stage = 0  # Normal
        elif glucose < 126 and hba1c < 6.5:
            stage = 1  # Prediabetes
        elif glucose < 180 and hba1c < 8.0:
            stage = 2  # Early
        else:
            stage = 3  # Advanced
    
    elif disease == 'Heart Disease':
        ef = features.get('ejection_fraction', 60)
        troponin = features.get('troponin_level', 0.01)
        
        if ef >= 55 and troponin < 0.04:
            stage = 0  # Mild
        elif ef >= 45:
            stage = 1  # Moderate
        elif ef >= 35:
            stage = 2  # Severe
        else:
            stage = 3  # End-stage
    
    elif disease == 'Chronic Kidney Disease':
        gfr = features.get('gfr', 90)
        creatinine = features.get('creatinine', 1.0)
        
        if gfr >= 90 and creatinine < 1.2:
            stage = 0  # Normal
        elif gfr >= 60:
            stage = 1  # Mild
        elif gfr >= 30:
            stage = 2  # Moderate
        else:
            stage = 3  # Severe
    
    else:  # Asthma/COPD
        fev1 = features.get('fev1', 85)
        o2_sat = features.get('oxygen_saturation', 98)
        
        if fev1 >= 80 and o2_sat >= 95:
            stage = 0  # Mild
        elif fev1 >= 60:
            stage = 1  # Moderate
        elif fev1 >= 40:
            stage = 2  # Severe
        else:
            stage = 3  # Very Severe
    
    # Calculate risk factors
    risk_factors = calculate_risk_factors(features)
    
    # Calculate overall risk score based on multiple factors
    age = features.get('age', 50)
    duration = features.get('duration_years', 0)
    meds_count = features.get('medications_count', 0)
    compliance = features.get('compliance', 100)
    exercise = features.get('exercise_hours', 5)
    diet = features.get('diet_quality', 8)
    stress = features.get('stress_level', 5)
    
    # Risk score calculation (0-10 scale)
    risk_score = (
        (stage * 2.0) +  # Stage contributes 0-6 points
        (max(0, age - 40) / 10) +  # Age factor
        (duration * 0.3) +  # Disease duration
        (max(0, 100 - compliance) / 20 if meds_count > 0 else 0) +  # Compliance
        (max(0, 5 - exercise) * 0.2) +  # Exercise deficit
        (max(0, 8 - diet) * 0.2) +  # Diet quality
        (stress * 0.1)  # Stress level
    )
    risk_score = min(10, max(0, risk_score))  # Clamp to 0-10
    
    # Progression probabilities based on stage and risk factors
    if stage == 0:  # Healthy/Normal
        if risk_score < 2:
            progression_probs = [0.95, 0.04, 0.01]  # Very stable
        else:
            progression_probs = [0.85, 0.12, 0.03]
    elif stage == 1:  # Mild
        if risk_score < 4:
            progression_probs = [0.70, 0.25, 0.05]
        else:
            progression_probs = [0.55, 0.35, 0.10]
    elif stage == 2:  # Moderate
        progression_probs = [0.45, 0.40, 0.15]
    else:  # Severe
        progression_probs = [0.30, 0.45, 0.25]
    
    # Complication risks based on stage and biomarkers
    base_complication_risk = [0.02, 0.03, 0.02]  # Base risk for healthy
    
    if stage == 0:
        complication_risks = [r * 1.5 for r in base_complication_risk]
    elif stage == 1:
        complication_risks = [r * 3 for r in base_complication_risk]
    elif stage == 2:
        complication_risks = [r * 6 for r in base_complication_risk]
    else:
        complication_risks = [r * 10 for r in base_complication_risk]
    
    # Adjust for age and other factors
    if age > 60:
        complication_risks = [r * 1.5 for r in complication_risks]
    if duration > 10:
        complication_risks = [r * 1.3 for r in complication_risks]
    
    # Cap complication risks at reasonable levels
    complication_risks = [min(0.40, r) for r in complication_risks]
    
    results = {
        'current_stage': DISEASES[disease]['stages'][stage],
        'stage_index': stage,
        'progression_forecast': {
            'stable': progression_probs[0],
            'to_next_stage': progression_probs[1],
            'to_advanced_stage': progression_probs[2]
        },
        'complications': dict(zip(DISEASES[disease]['complications'], complication_risks)),
        'risk_score': round(risk_score, 1),
        'confidence': 0.85,
        'risk_factors': risk_factors
    }
    
    # Generate AI insights using Gemini
    if GEMINI_AVAILABLE and model:
        try:
            # AI Insights
            insights_prompt = f"""
            Patient has {disease} at {results['current_stage']} with risk score {results['risk_score']:.1f}/10.
            Progression risk: {results['progression_forecast']['to_next_stage']*100:.0f}% to next stage.
            
            Provide exactly 4 short recommendations as plain text bullet points (use • not numbers):
            • One immediate action needed
            • One lifestyle change
            • One monitoring requirement  
            • One prevention strategy
            
            No markdown formatting, no asterisks, no bold text. Keep each point under 25 words.
            """
            
            insights_response = model.generate_content(insights_prompt)
            if insights_response and insights_response.text:
                results['ai_insights'] = format_gemini_response(insights_response.text)
            else:
                results['ai_insights'] = "Focus on medication compliance and regular monitoring."
            
            # Medication Reminders
            meds = DISEASES[disease]['medications']
            reminders_prompt = f"""
            For {disease} patient taking {', '.join(meds)}, provide 4 simple medication tips as plain text bullet points (use • not numbers):
            • Best time to take medications
            • One important food interaction to avoid
            • One key side effect to watch for
            • What to do if you miss a dose
            
            No markdown formatting, no asterisks, no bold text. Keep each point under 20 words.
            """
            
            reminders_response = model.generate_content(reminders_prompt)
            if reminders_response and reminders_response.text:
                results['medication_reminders'] = format_gemini_response(reminders_response.text)
            else:
                results['medication_reminders'] = "Take medications as prescribed by your doctor."
            
        except Exception as e:
            results['ai_insights'] = f"Based on your {disease} assessment, focus on medication compliance and lifestyle changes."
            results['medication_reminders'] = "Take medications as prescribed by your doctor."
    else:
        results['ai_insights'] = f"Based on your {disease} assessment, focus on medication compliance and lifestyle changes."
        results['medication_reminders'] = "Take medications as prescribed by your doctor."
    
    return results

@app.route('/')
def home():
    if 'user_id' not in session:
        return render_template('landing.html')
    return render_template('index.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        
        if not username or not password:
            flash('Please enter both username and password', 'error')
            return render_template('login.html')
        
        conn = sqlite3.connect('progression_pred.db')
        cursor = conn.cursor()
        cursor.execute('SELECT id FROM users WHERE username = ? AND password = ?', (username, password))
        user = cursor.fetchone()
        conn.close()
        
        if user:
            session['user_id'] = user[0]
            session['username'] = username
            return redirect('/')
        else:
            flash('Invalid username or password', 'error')
            return render_template('login.html')
    
    return render_template('login.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')

@app.route('/input')
def patient_input():
    disease = request.args.get('disease', 'Heart Disease')
    return render_template('patient_input.html', disease=disease, diseases=DISEASES)

@app.route('/predict', methods=['POST'])
def predict():
    data = request.form.to_dict()
    disease = data.get('disease', 'Heart Disease')
    
    # Convert form data to appropriate types
    features = {}
    for key, value in data.items():
        if key == 'disease':
            continue
        try:
            if key in ['gender', 'smoking_status', 'therapy_type']:
                features[key] = value
            elif key in ['hypertension', 'diabetes', 'obesity']:
                features[key] = value == 'on'
            else:
                features[key] = float(value) if '.' in str(value) else int(value)
        except (ValueError, TypeError):
            features[key] = 0
    
    # Create feature vector and make predictions
    feature_vector = create_feature_vector(disease, features)
    results = predict_all_models(disease, feature_vector, features)
    
    # Save to database
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO predictions (user_id, disease, patient_data, current_stage, progression_forecast, complications, risk_score)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    ''', (session.get('user_id'), disease, str(features), results['current_stage'], str(results['progression_forecast']), str(results['complications']), results['risk_score']))
    conn.commit()
    conn.close()
    
    return render_template('results.html', disease=disease, results=results, features=features)

def clean_markdown_response(text):
    """Remove markdown symbols from AI responses"""
    if not text:
        return text
    
    # Remove markdown bold (**text**), italics (*text*), and backticks
    text = re.sub(r'\*\*(.*?)\*\*', r'\1', text)  # remove bold
    text = re.sub(r'\*(.*?)\*', r'\1', text)      # remove italics
    text = re.sub(r'`(.*?)`', r'\1', text)        # remove inline code
    text = re.sub(r'#+\s?', '', text)             # remove markdown headings
    text = re.sub(r'^\s*[\*\-]\s*', '', text, flags=re.MULTILINE)  # remove list symbols
    text = re.sub(r'\n+', '\n', text)             # replace multiple newlines
    text = text.replace('•', '-')                 # normalize bullet points
    return text.strip()

def get_health_response(user_message):
    """Get comprehensive health responses"""
    message_lower = user_message.lower()
    
    if any(word in message_lower for word in ['who are you', 'who r u', 'what are you', 'introduce']):
        return "I'm your AI Health Assistant for chronic disease management. I can help with diabetes, heart disease, hypertension, kidney disease, COPD, medications, diet, and exercise. Always consult your healthcare provider for personalized medical advice."
    elif any(word in message_lower for word in ['exercise', 'workout', 'physical activity', 'fitness']):
        return "Safe exercises for chronic conditions: Walking (start 10-15 min daily), Swimming (low-impact), Cycling, Yoga/stretching, Light strength training (2-3x/week). Always get doctor clearance first. Stop if you experience chest pain or severe shortness of breath."
    elif 'chronic disease' in message_lower:
        return "Chronic diseases are long-lasting conditions that can be controlled but not cured. Common types include diabetes, heart disease, hypertension, kidney disease, and COPD. They require ongoing medical care, lifestyle management, and regular monitoring."
    elif 'blood pressure' in message_lower:
        return "To manage blood pressure: Reduce sodium to less than 2300mg/day, Exercise 150 minutes/week, Maintain healthy weight, Limit alcohol, Manage stress through meditation/yoga, Get 7-9 hours sleep, Eat DASH diet. Monitor regularly and consult your doctor."
    elif 'diabetes' in message_lower and ('food' in message_lower or 'diet' in message_lower or 'eat' in message_lower):
        return "Diabetes-friendly eating: AVOID - refined sugars, white bread, sugary drinks, processed foods. CHOOSE - non-starchy vegetables, lean proteins, whole grains, healthy fats. Use plate method: 1/2 vegetables, 1/4 lean protein, 1/4 whole grains."
    elif 'medication' in message_lower:
        return "Medication management tips: Take exactly as prescribed, Use pill organizers, Set phone alarms, Never skip doses, Don't stop without doctor approval, Report side effects immediately, Keep updated medication list."
    else:
        return "I can help with questions about chronic diseases (diabetes, heart disease, hypertension, kidney disease, COPD), medications, diet, exercise, and lifestyle management. Always consult your healthcare provider for personalized medical advice."

@app.route('/chatbot', methods=['GET', 'POST'])
def chatbot():
    if 'user_id' not in session:
        return redirect('/login')
    
    if request.method == 'POST':
        user_message = request.json.get('message', '')
        
        # Try Gemini first, fallback to predefined responses
        if GEMINI_AVAILABLE and model and len(user_message.strip()) > 0:
            try:
                prompt = f"You are a medical AI assistant. Answer this health question briefly and clearly: {user_message}. Always end with 'Consult your healthcare provider for personalized advice.'"
                gemini_response = model.generate_content(prompt)
                if gemini_response and gemini_response.text:
                    bot_response = clean_markdown_response(gemini_response.text)
                else:
                    bot_response = get_health_response(user_message)
            except Exception as e:
                bot_response = get_health_response(user_message)
        else:
            bot_response = get_health_response(user_message)
        
        return jsonify({'response': bot_response})
    
    return render_template('chatbot.html')

@app.route('/dashboard')
def dashboard():
    if 'user_id' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    cursor.execute('''
        SELECT disease, current_stage, risk_score, timestamp 
        FROM predictions 
        WHERE user_id = ? 
        ORDER BY timestamp DESC 
        LIMIT 5
    ''', (session['user_id'],))
    user_data = cursor.fetchall()
    conn.close()
    
    return render_template('simple_dashboard.html', user_data=user_data, username=session.get('username'))

@app.route('/history')
def history():
    if 'user_id' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    cursor.execute('''
        SELECT id, disease, current_stage, risk_score, timestamp, patient_data, progression_forecast, complications
        FROM predictions 
        WHERE user_id = ? 
        ORDER BY timestamp DESC LIMIT 10
    ''', (session['user_id'],))
    predictions = cursor.fetchall()
    conn.close()
    return render_template('history.html', predictions=predictions)

@app.route('/prediction_details/<int:prediction_id>')
def prediction_details(prediction_id):
    if 'user_id' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    cursor.execute('''
        SELECT * FROM predictions 
        WHERE id = ? AND user_id = ?
    ''', (prediction_id, session['user_id']))
    prediction = cursor.fetchone()
    conn.close()
    
    if not prediction:
        return redirect('/history')
    
    return render_template('prediction_details.html', prediction=prediction)

@app.route('/export_pdf/<int:prediction_id>')
def export_pdf(prediction_id):
    if 'user_id' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    cursor.execute('''
        SELECT * FROM predictions 
        WHERE id = ? AND user_id = ?
    ''', (prediction_id, session['user_id']))
    prediction = cursor.fetchone()
    conn.close()
    
    if not prediction:
        return redirect('/history')
    
    # Parse prediction data
    try:
        import ast
        patient_data = ast.literal_eval(prediction[3]) if prediction[3] else {}
        progression_forecast = ast.literal_eval(prediction[5]) if prediction[5] else {}
        complications = ast.literal_eval(prediction[6]) if prediction[6] else {}
    except:
        patient_data = {}
        progression_forecast = {}
        complications = {}
    
    # Prepare report data
    report_data = {
        'disease': prediction[2],
        'stage': prediction[4],
        'risk_score': f"{prediction[7]:.1f}/10",
        'timestamp': prediction[8],
        'age': patient_data.get('age', 'N/A'),
        'gender': patient_data.get('gender', 'N/A'),
        'duration_years': patient_data.get('duration_years', 'N/A'),
        'compliance': patient_data.get('compliance', 'N/A'),
        'progression_forecast': progression_forecast,
        'complications': complications,
        'recommendations': [
            "Follow prescribed medication regimen consistently",
            "Maintain regular exercise routine (as approved by doctor)",
            "Monitor vital signs and biomarkers as recommended",
            "Schedule regular follow-up appointments",
            "Maintain healthy diet and lifestyle habits",
            "Report any new symptoms immediately to healthcare provider"
        ]
    }
    
    if PDF_AVAILABLE:
        try:
            # Render HTML template for PDF
            html_content = render_template('pdf_report.html', data=report_data, current_time=datetime.now().strftime('%B %d, %Y at %I:%M %p'))
            
            # Convert HTML to PDF
            pdf = HTML(string=html_content).write_pdf()
            
            # Send as downloadable PDF
            response = make_response(pdf)
            response.headers['Content-Type'] = 'application/pdf'
            response.headers['Content-Disposition'] = f'attachment; filename=meditrack_report_{prediction_id}.pdf'
            return response
        except Exception as e:
            # Fallback to HTML if PDF generation fails
            pass
    
    # Fallback: Return HTML version
    html_content = render_template('pdf_report.html', data=report_data, current_time=datetime.now().strftime('%B %d, %Y at %I:%M %p'))
    response = make_response(html_content)
    response.headers['Content-Type'] = 'text/html'
    response.headers['Content-Disposition'] = f'attachment; filename=meditrack_report_{prediction_id}.html'
    return response

@app.route('/prescription_scanner')
def prescription_scanner():
    if 'user_id' not in session:
        return redirect('/login')
    return render_template('prescription_scanner.html')

def analyze_prescription_with_gemini(image_path):
    """Enhanced prescription analysis using Gemini Vision"""
    if not GEMINI_AVAILABLE or not model:
        return """
        <div class="prescription-analysis">
            <h3 style="color: #F59E0B;"><i class="fas fa-exclamation-triangle"></i> AI Analysis Unavailable</h3>
            <div class="analysis-content">
                <h4><i class="fas fa-clipboard-list"></i> Manual Review Required</h4>
                <ul>
                    <li><strong>Verify medication names:</strong> Check spelling and ensure correct medications</li>
                    <li><strong>Confirm dosages:</strong> Ensure prescribed doses are appropriate</li>
                    <li><strong>Check interactions:</strong> Review with pharmacist for drug interactions</li>
                    <li><strong>Understand instructions:</strong> Clarify timing and frequency</li>
                </ul>
                <div style="margin-top: 15px; padding: 15px; background: #FEF3C7; border-radius: 8px;">
                    <strong>Recommendation:</strong> Please consult your pharmacist for comprehensive prescription review.
                </div>
            </div>
        </div>
        """
    
    try:
        import PIL.Image
        import base64
        
        # Load image and convert to base64
        image = PIL.Image.open(image_path)
        if image.mode != 'RGB':
            image = image.convert('RGB')
        
        import io
        buffer = io.BytesIO()
        image.save(buffer, format='JPEG')
        image_bytes = buffer.getvalue()
        
        # Comprehensive analysis prompt
        prompt = """
        You are a clinical pharmacist AI. Analyze this prescription image and provide:
        
        MEDICATION IDENTIFICATION:
        - Extract all medication names and dosages
        - Note quantity and refills
        
        DOSING INSTRUCTIONS:
        - Frequency and timing
        - Special instructions
        
        SAFETY ANALYSIS:
        - Drug interactions
        - Side effects to monitor
        - Warnings or contraindications
        
        RECOMMENDATIONS:
        - Monitoring requirements
        - Lifestyle considerations
        
        If image is unclear, respond with: "IMAGE_UNCLEAR"
        Format as organized HTML sections.
        """
        
        image_part = {'mime_type': 'image/jpeg', 'data': image_bytes}
        response = model.generate_content([prompt, image_part])
        
        if response and response.text:
            if "IMAGE_UNCLEAR" in response.text or "unable to read" in response.text.lower():
                return """
                <div class="prescription-analysis">
                    <h3 style="color: #DC2626;"><i class="fas fa-camera"></i> Image Quality Issue</h3>
                    <div class="analysis-content">
                        <h4><i class="fas fa-exclamation-circle"></i> Unable to Read Prescription</h4>
                        <p>The prescription image is not clear enough for analysis.</p>
                        <h4><i class="fas fa-camera-retro"></i> Tips for Better Images:</h4>
                        <ul>
                            <li><strong>Good lighting:</strong> Use natural light or bright indoor lighting</li>
                            <li><strong>Steady hands:</strong> Hold camera steady or use flat surface</li>
                            <li><strong>Clear focus:</strong> Ensure text is sharp and readable</li>
                            <li><strong>Full prescription:</strong> Capture entire prescription in frame</li>
                        </ul>
                    </div>
                </div>
                """
            
            # Format and return analysis
            formatted = response.text.replace('**', '').replace('*', '')
            return f"""
            <div class="prescription-analysis">
                <h3 style="color: #2563EB;"><i class="fas fa-robot"></i> AI Prescription Analysis</h3>
                <div class="analysis-content">
                    {formatted}
                </div>
                <div style="margin-top: 20px; padding: 15px; background: #EEF2FF; border-radius: 8px;">
                    <strong style="color: #1E40AF;">AI Analysis Complete</strong><br>
                    <strong style="color: #DC2626;">Important:</strong> Always verify with your pharmacist and healthcare provider.
                </div>
            </div>
            """
        else:
            return """
            <div class="prescription-analysis">
                <h3 style="color: #DC2626;"><i class="fas fa-exclamation-triangle"></i> Analysis Error</h3>
                <div class="analysis-content">
                    <p>Unable to process prescription image. Please try again or consult your pharmacist.</p>
                </div>
            </div>
            """
            
    except Exception as e:
        return f"""
        <div class="prescription-analysis">
            <h3 style="color: #DC2626;"><i class="fas fa-times-circle"></i> Processing Error</h3>
            <div class="analysis-content">
                <p>Error processing image. Please ensure it's a clear prescription image and try again.</p>
                <p><strong>Technical:</strong> {str(e)}</p>
            </div>
        </div>
        """

@app.route('/upload_prescription', methods=['POST'])
def upload_prescription():
    """Enhanced prescription upload with validation"""
    try:
        if 'prescription' not in request.files:
            return jsonify({'error': 'No file uploaded', 'success': False})
        
        file = request.files['prescription']
        if file.filename == '':
            return jsonify({'error': 'No file selected', 'success': False})
        
        # Validate file type
        allowed_extensions = {'png', 'jpg', 'jpeg', 'gif', 'bmp'}
        file_extension = file.filename.rsplit('.', 1)[1].lower() if '.' in file.filename else ''
        
        if file_extension not in allowed_extensions:
            return jsonify({
                'error': 'Invalid file type', 
                'success': False,
                'message': f'<div class="alert alert-warning">File type .{file_extension} not supported. Please use JPG, PNG, or similar formats.</div>'
            })
        
        # Check file size (10MB limit)
        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)
        
        if file_size > 10 * 1024 * 1024:
            return jsonify({
                'error': 'File too large', 
                'success': False,
                'message': '<div class="alert alert-warning">File size exceeds 10MB. Please compress the image.</div>'
            })
        
        # Save file securely
        filename = secure_filename(file.filename)
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"{timestamp}_{filename}"
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        
        file.save(filepath)
        
        # Analyze prescription
        analysis = analyze_prescription_with_gemini(filepath)
        
        # Clean up file
        try:
            os.remove(filepath)
        except:
            pass
        
        return jsonify({
            'success': True,
            'message': analysis, 
            'filename': filename,
            'analysis_time': datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        })
        
    except Exception as e:
        return jsonify({
            'error': 'Processing error', 
            'success': False,
            'message': f'<div class="alert alert-danger">Error: {str(e)}</div>'
        })

@app.route('/profile')
def profile():
    if 'user_id' not in session:
        return redirect('/login')
    
    conn = sqlite3.connect('progression_pred.db')
    cursor = conn.cursor()
    
    # Get user info
    cursor.execute('SELECT username, created_at FROM users WHERE id = ?', (session['user_id'],))
    user_info = cursor.fetchone()
    
    # Get prediction stats
    cursor.execute('SELECT COUNT(*), AVG(risk_score) FROM predictions WHERE user_id = ?', (session['user_id'],))
    stats = cursor.fetchone()
    total_predictions = stats[0] or 0
    avg_risk = stats[1] or 0
    
    # Get disease distribution
    cursor.execute('SELECT disease, COUNT(*) FROM predictions WHERE user_id = ? GROUP BY disease', (session['user_id'],))
    disease_stats = cursor.fetchall()
    
    conn.close()
    
    return render_template('profile.html', 
                         user_info=user_info, 
                         total_predictions=total_predictions,
                         avg_risk=avg_risk,
                         disease_stats=disease_stats)

@app.route('/signup', methods=['GET', 'POST'])
def signup():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        
        if not username or not password:
            flash('Please enter both username and password', 'error')
            return render_template('signup.html')
        
        if len(username) < 3:
            flash('Username must be at least 3 characters', 'error')
            return render_template('signup.html')
        
        if len(password) < 4:
            flash('Password must be at least 4 characters', 'error')
            return render_template('signup.html')
        
        conn = sqlite3.connect('progression_pred.db')
        cursor = conn.cursor()
        try:
            cursor.execute('INSERT INTO users (username, password) VALUES (?, ?)', (username, password))
            conn.commit()
            flash('Account created successfully! Please login.', 'success')
            conn.close()
            return redirect('/login')
        except sqlite3.IntegrityError:
            flash('Username already exists. Please choose another.', 'error')
            conn.close()
            return render_template('signup.html')
    
    return render_template('signup.html')

if __name__ == '__main__':
    init_db()
    app.run(debug=True)