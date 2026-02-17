import os
import json
import re
from datetime import datetime, timedelta
from PIL import Image
import google.generativeai as genai
from flask import Flask, render_template, request, jsonify, redirect, url_for, flash
from flask_login import LoginManager, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv

# Import database models
from models import db, User, Expense

load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-key')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///wiseup.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = 'uploads'

db.init_app(app)
login_manager = LoginManager()
login_manager.login_view = 'auth'
login_manager.init_app(app)

# --- GEMINI CONFIGURATION ---
# We use 'gemini-1.5-flash' which is the current fast model.
# If Google releases a '2.5' in the future, just change this string.
GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
if GEMINI_KEY:
    genai.configure(api_key=GEMINI_KEY)
    model = genai.GenerativeModel('gemini-2.5-flash')
else:
    print("CRITICAL WARNING: GEMINI_API_KEY is missing in .env file")

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

# --- ROUTES ---

@app.route('/')
def index():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard'))
    return redirect(url_for('auth'))

@app.route('/auth', methods=['GET', 'POST'])
def auth():
    if request.method == 'POST':
        action = request.form.get('action')
        email = request.form.get('email')
        password = request.form.get('password')

        if action == 'register':
            if User.query.filter_by(email=email).first():
                flash('Email exists.', 'error')
                return redirect(url_for('auth'))
            
            # Simple password check for demo purposes (You can add the complex one back if needed)
            if len(password) < 4: 
                flash('Password too short', 'error')
                return redirect(url_for('auth'))

            new_user = User(email=email, password_hash=generate_password_hash(password))
            db.session.add(new_user)
            db.session.commit()
            login_user(new_user)
            return redirect(url_for('dashboard'))

        elif action == 'login':
            user = User.query.filter_by(email=email).first()
            if user and check_password_hash(user.password_hash, password):
                login_user(user)
                return redirect(url_for('dashboard'))
            flash('Invalid credentials.', 'error')
    
    return render_template('auth.html')

@app.route('/dashboard')
@login_required
def dashboard():
    # Verdict Logic
    one_week_ago = datetime.utcnow() - timedelta(days=7)
    impulsive_cats = ['Food & Drinks', 'Entertainment', 'Shopping']
    
    recent_impulsive = Expense.query.filter(
        Expense.user_id == current_user.id,
        Expense.date >= one_week_ago,
        Expense.category.in_(impulsive_cats)
    ).all()
    
    impulsive_total = sum(e.amount for e in recent_impulsive)
    verdict = "Impulsive" if impulsive_total > 5000 else "Controlled"
    
    expenses = Expense.query.filter_by(user_id=current_user.id).order_by(Expense.date.desc()).all()
    
    categories = {}
    total_spending = 0
    for exp in expenses:
        categories[exp.category] = categories.get(exp.category, 0) + exp.amount
        total_spending += exp.amount

    return render_template('dashboard.html', 
                           expenses=expenses, 
                           verdict=verdict, 
                           total_spending=total_spending,
                           chart_data=categories)

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('auth'))

# --- API: ADD EXPENSE ---
@app.route('/api/add_expense', methods=['POST'])
@login_required
def add_expense():
    data = request.json
    try:
        new_expense = Expense(
            amount=float(data['amount']),
            description=data['description'],
            category=data['category'],
            user_id=current_user.id
        )
        db.session.add(new_expense)
        db.session.commit()
        return jsonify({'status': 'success'})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 400

# --- API: GEMINI ADVICE ---
@app.route('/api/get_advice', methods=['POST'])
@login_required
def get_advice():
    expenses = Expense.query.filter_by(user_id=current_user.id).order_by(Expense.date.desc()).limit(5).all()
    summary = "\n".join([f"- {e.category}: ₹{e.amount} ({e.description})" for e in expenses])
    
    prompt = f"""
    You are WiseUp, an Indian financial mentor for students.
    Currency: Indian Rupees (₹).
    
    Recent spending:
    {summary}
    
    Give 1 sentence of strict feedback and 1 sentence of encouragement. Use Indian context if applicable.
    """
    try:
        response = model.generate_content(prompt)
        return jsonify({'advice': response.text})
    except Exception as e:
        return jsonify({'advice': "Gemini is connecting... (Check API Key)"})

# --- API: SCAN BILL (FIXED) ---
@app.route('/api/scan_bill', methods=['POST'])
@login_required
def scan_bill():
    if 'file' not in request.files:
        return jsonify({'error': 'No file uploaded'}), 400
    
    file = request.files['file']
    if file.filename == '':
        return jsonify({'error': 'No file selected'}), 400

    try:
        img = Image.open(file.stream)
        
        # STRICT PROMPT FOR RUPEES
        prompt = """
        You are an OCR scanner for Indian receipts.
        Analyze this image and extract:
        1. 'amount': The total grand total. Ignore currency symbols like '$' or '€', assume it is Indian Rupees (₹). Return ONLY the number (float).
        2. 'description': The merchant name or main item (string).
        3. 'category': One of [Food & Drinks, Transport, Shopping, Entertainment, Education, Other].
        
        Output strictly valid JSON:
        {"amount": 150.00, "description": "Dominos Pizza", "category": "Food & Drinks"}
        """
        
        response = model.generate_content([prompt, img])
        
        # CLEANUP JSON (Gemini sometimes adds ```json blocks)
        raw_text = response.text
        if "```json" in raw_text:
            raw_text = raw_text.split("```json")[1].split("```")[0]
        elif "```" in raw_text:
            raw_text = raw_text.split("```")[1].split("```")[0]
            
        data = json.loads(raw_text.strip())
        
        return jsonify({
            'status': 'success',
            'amount': data.get('amount', 0),
            'description': data.get('description', 'Scanned Item'),
            'category': data.get('category', 'Other')
        })

    except Exception as e:
        print(f"SCAN ERROR: {e}")
        return jsonify({'error': str(e)}), 500

# --- IMPORTANT: Move this OUTSIDE the 'if' block ---
# This ensures tables are created even when Gunicorn starts the app
with app.app_context():
    db.create_all()

if __name__ == '__main__':
    # This block only runs when YOU run 'python app.py' locally
    app.run(debug=True)
